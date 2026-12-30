"""Bounded, resumable retroactive derivation sweep over one project's store.

The reactive derivation hooks (``sase plan propose``, ``sase artifact
create``, the sidecar commit path) only see documents created or committed
after their hooks landed. This sweep covers everything that existed before
them: it walks every ``plan:``/``research:`` document the project's sidecar
roots hold, deriving and persisting candidates for whichever ones a caller has
not already swept.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
import time
from typing import Any

from sase.artifact_links.derive import (
    DerivableDocument,
    DerivedLinkCandidate,
    derive_candidate_links,
)
from sase.sdd._artifact_link_authorize import classify_machine_writable_sidecar_roots
from sase.sdd._artifact_link_incremental import (
    ArtifactLinkReconcileMemo,
    combine_reconcile_fingerprint,
    reconcile_input_fingerprint,
    store_backed_rows_digest,
    unrepairable_refs_fingerprint,
)
from sase.sdd._artifact_link_store_support import is_projected_row, kind_of_ref
from sase.sdd._artifact_link_snapshot_memo import artifact_link_snapshot_memo
from sase.sdd._artifact_link_store_aggregate import (
    ArtifactLinkAggregateWriteDeferred,
)
from sase.sdd._artifact_link_store_reconcile import (
    AGGREGATE_WRITE_DEFERRED_DIAGNOSTIC,
)
from sase.sdd.approved_plan_archive import ApprovedPlan, approved_plans
from sase.sdd.approved_plan_tasks import PlanLinkPass, read_link_beads
from sase.sdd.artifact_link_derivation import (
    ArtifactLinkDerivationInputs,
    artifact_link_derivation_inputs,
    persist_derived_link_candidates,
)
from sase.sdd.artifact_link_store import (
    ArtifactLinkStore,
    canonicalize_artifact_link_ref,
)
from sase.sdd.referenced_by_index import REFERENCED_BY_LINKS_DIR

_SWEEP_KINDS = ("plan", "research")
_SWEEP_CREATED_BY = "sase"
_PERSIST_CHUNK_SIZE = 50
# A full reconcile starts only with this many times its estimate left.
_FULL_PASS_ESTIMATE_MARGIN = 1.5


@dataclass(frozen=True)
class _ArtifactLinkBackfillReport:
    """Outcome of one bounded sweep batch."""

    upgrade_complete: bool = True
    total_pending: int = 0
    scanned: int = 0
    candidates: int = 0
    persisted: int = 0
    remaining: int = 0
    errors: tuple[str, ...] = ()
    phase_seconds: tuple[tuple[str, float], ...] = ()


def sweepable_artifact_link_documents(
    store: ArtifactLinkStore,
    *,
    already_swept: frozenset[str] = frozenset(),
) -> tuple[DerivableDocument, ...]:
    """Return every derivable document *store* holds, minus *already_swept*.

    Ordered by ref for determinism across ticks. A document whose kind's
    sidecar root is not configured for this project contributes nothing.
    """

    documents: list[DerivableDocument] = []
    for kind in _SWEEP_KINDS:
        root = store.sidecar_roots.get(kind)
        if root is None or not root.is_dir():
            continue
        resolved_root = root.expanduser().resolve(strict=False)
        for path in sorted(resolved_root.rglob("*.md")):
            relative = path.relative_to(resolved_root)
            if relative.parts[:1] == (REFERENCED_BY_LINKS_DIR,):
                continue
            ref = canonicalize_artifact_link_ref(f"{kind}:{relative.as_posix()}")
            if ref in already_swept:
                continue
            documents.append(DerivableDocument(ref=ref, path=path))
    documents.sort(key=lambda document: document.ref)
    return tuple(documents)


@artifact_link_snapshot_memo()
def run_artifact_link_backfill_batch(
    store: ArtifactLinkStore,
    *,
    already_swept: frozenset[str],
    batch_size: int,
    deadline: float | None = None,
    persist_deadline: float | None = None,
    upgrade: dict[str, tuple[str, str | None]] | None = None,
    artifacts_dir: str | Path | None = None,
) -> tuple[_ArtifactLinkBackfillReport, frozenset[str]]:
    """Derive and persist one bounded batch of not-yet-swept documents.

    Returns the batch report plus the updated swept-ref set: *already_swept*
    plus every document this call examined, whether or not it produced a
    candidate, so a repeat call over an unchanged tree is a fast no-op.
    """

    evidence = PlanLinkPass(store)
    sdd = store.sdd_store
    check_tasks = bool(
        sdd
        and sdd.is_sidecar_storage
        and (sdd.beads_remote_url or "beads" in sdd.unresolved_sidecars)
    )
    upgrade_complete = True
    verified: dict[str, ApprovedPlan] = {}
    if upgrade is not None and check_tasks:
        # Never partially invalidate the checkpoint. Only the blob scan cursor
        # survives a timeout, not a promise that those links reached the beads.
        try:
            plans = approved_plans(
                store.sidecar_roots["plan"],
                already_swept,
                deadline=deadline,
                checked=upgrade,
            )
            candidates = evidence.candidates(plans)
            already_swept = already_swept.difference(candidates)
            verified = {
                ref: plan
                for ref, plan in candidates.items()
                if plan.content is not None
            }
        except Exception:
            # New, unrelated documents can still make progress while this
            # project's old checkpoint waits for the store or its history.
            upgrade_complete = False

    if upgrade is not None and deadline is not None and time.monotonic() >= deadline:
        if not upgrade_complete:
            return _ArtifactLinkBackfillReport(upgrade_complete=False), already_swept
        pending = sweepable_artifact_link_documents(store, already_swept=already_swept)
        return (
            _ArtifactLinkBackfillReport(
                upgrade_complete=True,
                total_pending=len(pending),
                remaining=len(pending),
            ),
            already_swept,
        )
    report, updated = _run_pending_batch(
        store,
        already_swept=already_swept,
        batch_size=batch_size,
        deadline=deadline,
        persist_deadline=persist_deadline,
        artifacts_dir=artifacts_dir,
        evidence=evidence if check_tasks else None,
        verified=verified,
    )
    if not upgrade_complete:
        report = replace(
            report,
            upgrade_complete=False,
            errors=(*report.errors, "approved plan scan incomplete"),
        )
    return report, updated


def _run_pending_batch(
    store: ArtifactLinkStore,
    *,
    already_swept: frozenset[str],
    batch_size: int,
    deadline: float | None,
    persist_deadline: float | None,
    artifacts_dir: str | Path | None,
    evidence: PlanLinkPass | None,
    verified: Mapping[str, ApprovedPlan],
) -> tuple[_ArtifactLinkBackfillReport, frozenset[str]]:

    phases: list[tuple[str, float]] = []
    documents_started = time.monotonic()
    pending = sweepable_artifact_link_documents(store, already_swept=already_swept)
    phases.append(("documents", time.monotonic() - documents_started))
    if not pending:
        return (
            _ArtifactLinkBackfillReport(phase_seconds=tuple(phases)),
            already_swept,
        )

    needed_roots: dict[str, Path] = {}
    for document in pending:
        kind = kind_of_ref(document.ref)
        root = store.sidecar_roots.get(kind)
        if root is not None:
            needed_roots[kind] = root
    writable_roots, skip_diagnostics = classify_machine_writable_sidecar_roots(
        needed_roots
    )
    work = tuple(
        document for document in pending if kind_of_ref(document.ref) in writable_roots
    )
    if not work:
        return (
            _ArtifactLinkBackfillReport(
                total_pending=len(pending),
                remaining=len(pending),
                errors=skip_diagnostics,
                phase_seconds=tuple(phases),
            ),
            already_swept,
        )

    batch = work[: max(0, batch_size)]
    if not batch:
        return (
            _ArtifactLinkBackfillReport(
                total_pending=len(pending),
                remaining=len(pending),
                errors=skip_diagnostics,
                phase_seconds=tuple(phases),
            ),
            already_swept,
        )

    updated_swept = set(already_swept)
    candidates = 0
    persisted = 0
    errors: list[str] = []
    scanned = 0
    inputs_started = time.monotonic()
    deferred_refs: set[str] = set()
    approvals: dict[str, ApprovedPlan] = {}
    if evidence is not None:
        beads = evidence.beads
        derivation_inputs = artifact_link_derivation_inputs(
            store, known_bead_ids=beads.known if beads is not None else ()
        )
        refs = {doc.ref for doc in batch if doc.ref.startswith("plan:")}
        to_check = {ref: verified[ref] for ref in refs if ref in verified}
        unread = refs.difference(to_check)
        try:
            if unread:
                to_check.update(
                    approved_plans(
                        store.sidecar_roots["plan"], unread, deadline=deadline
                    )
                )
            refs = set(to_check)
            if to_check:
                approvals.update(evidence.missing(to_check))
        except Exception:
            deferred_refs.update(refs)
        if beads is None:
            # The old bead_id rule also depends on the failed read.
            for doc in batch:
                if doc.ref.startswith("plan:"):
                    try:
                        if "bead_id:" in doc.read_text():
                            deferred_refs.add(doc.ref)
                    except (OSError, UnicodeError):
                        deferred_refs.add(doc.ref)
        if deferred_refs:
            errors.append("approved plan checks deferred")
    else:
        derivation_inputs = artifact_link_derivation_inputs(store)
    phases.append(("inputs", time.monotonic() - inputs_started))
    projection_deadline = persist_deadline if persist_deadline is not None else deadline
    derive_seconds = 0.0
    persist_seconds = 0.0
    persist_subs: dict[str, float] = {}
    persist_order: list[str] = []
    for offset in range(0, len(batch), _PERSIST_CHUNK_SIZE):
        chunk = batch[offset : offset + _PERSIST_CHUNK_SIZE]
        derive_started = time.monotonic()
        candidates_by_ref = _derive_chunk_candidates(
            chunk, derivation_inputs, approvals
        )
        expected = {
            doc.ref: approvals[doc.ref].sponsor for doc in chunk if doc.ref in approvals
        }
        derive_seconds += time.monotonic() - derive_started
        chunk_candidates = tuple(
            candidate
            for document_candidates in candidates_by_ref.values()
            for candidate in document_candidates
        )
        persist_started = time.monotonic()
        outcome = persist_derived_link_candidates(
            store,
            chunk_candidates,
            created_by=_SWEEP_CREATED_BY,
            artifacts_dir=artifacts_dir,
            deadline=projection_deadline,
        )
        persist_seconds += time.monotonic() - persist_started
        for name, seconds in getattr(outcome, "phase_seconds", ()) or ():
            if name not in persist_subs:
                persist_order.append(name)
            persist_subs[name] = persist_subs.get(name, 0.0) + seconds
        scanned += len(chunk)
        candidates += len(chunk_candidates)
        persisted += outcome.persisted
        if expected and outcome.errors:
            errors.append("approved plan publication incomplete")
        else:
            errors.extend(outcome.errors)
        if outcome.deferred:
            break
        if expected:
            projected = read_link_beads(store)
            for ref, sponsor in expected.items():
                if projected is None or (ref, sponsor) not in projected.approved:
                    deferred_refs.add(ref)
        updated_swept.update(
            _swept_refs_after_chunk(
                store,
                candidates_by_ref={
                    ref: rows
                    for ref, rows in candidates_by_ref.items()
                    if ref not in deferred_refs
                },
                had_errors=bool(outcome.errors),
                errors=errors,
            )
        )
        if deadline is not None and time.monotonic() >= deadline:
            break
    phases.append(("derive", derive_seconds))
    phases.append(("persist", persist_seconds))
    phases.extend((name, persist_subs[name]) for name in persist_order)
    report = _ArtifactLinkBackfillReport(
        total_pending=len(pending),
        scanned=scanned,
        candidates=candidates,
        persisted=persisted,
        remaining=sum(1 for document in pending if document.ref not in updated_swept),
        errors=(*skip_diagnostics, *errors),
        phase_seconds=tuple(phases),
    )
    return report, frozenset(updated_swept)


def _derive_chunk_candidates(
    documents: Sequence[DerivableDocument],
    derivation_inputs: ArtifactLinkDerivationInputs,
    approvals: Mapping[str, ApprovedPlan],
) -> dict[str, tuple[DerivedLinkCandidate, ...]]:
    rows = {}
    for document in documents:
        plan = approvals.get(document.ref)
        if plan is not None:
            document = replace(document, committed_content=plan.content)
        rows[document.ref] = derive_candidate_links(
            (document,),
            known_bead_ids=derivation_inputs.known_bead_ids,
            task_bead_ids=(plan.sponsor,) if plan else (),
            agents_sidecar_root=derivation_inputs.agents_sidecar_root,
            is_agent_published=derivation_inputs.is_agent_published,
        )
    return rows


def _swept_refs_after_chunk(
    store: ArtifactLinkStore,
    *,
    candidates_by_ref: Mapping[str, Sequence[DerivedLinkCandidate]],
    had_errors: bool,
    errors: list[str],
) -> tuple[str, ...]:
    durable_keys = _stored_link_keys(store)
    parked_keys = _parked_link_keys(store)
    swept_refs: list[str] = []
    for ref, document_candidates in candidates_by_ref.items():
        if not document_candidates:
            swept_refs.append(ref)
            continue
        missing = [
            candidate
            for candidate in document_candidates
            if _candidate_key(candidate) not in durable_keys
            and _candidate_key(candidate) not in parked_keys
        ]
        if missing:
            if not had_errors:
                errors.append("derived link candidates were not durable")
            continue
        swept_refs.append(ref)
    return tuple(swept_refs)


def _parked_link_keys(store: ArtifactLinkStore) -> frozenset[tuple[str, str, str]]:
    from sase.sdd._artifact_link_outbox_parked import parked_artifact_link_keys
    from sase.sdd._artifact_link_project_identity import (
        resolve_artifact_link_project_identity,
    )

    identity = resolve_artifact_link_project_identity(
        store.project_key, store.sidecar_roots
    )
    return frozenset().union(
        *(
            parked_artifact_link_keys(key)
            for key in (store.project_key, *identity.local_former_keys)
        )
    )


def _candidate_key(candidate: DerivedLinkCandidate) -> tuple[str, str, str]:
    return (candidate.source_ref, candidate.relation, candidate.target_ref)


def _stored_link_keys(store: ArtifactLinkStore) -> frozenset[tuple[str, str, str]]:
    return frozenset(
        (
            str(row.get("source_ref") or ""),
            str(row.get("relation") or ""),
            str(row.get("target_ref") or ""),
        )
        for row in store.load_aggregate().get("rows", [])
        if not is_projected_row(row)
    )


@dataclass(frozen=True)
class _ArtifactLinkReconcileReport:
    """Outcome of one cross-workspace reconcile-and-repair pass.

    ``short_of_budget_seconds`` is set only when a full pass was needed but did
    not start: it is the time that was left, too little for the estimate.
    """

    repaired_renames: int = 0
    deferred_refs: int = 0
    skip_diagnostics: tuple[str, ...] = ()
    reconcile_skipped: bool = False
    projection_changed: bool = False
    rename_scan_skipped: bool = False
    short_of_budget_seconds: float | None = None


_RECONCILE_DEFERRED_DIAGNOSTIC = (
    "reconcile deadline expired; deferred dangling-ref repair"
)


@artifact_link_snapshot_memo()
def reconcile_and_repair_artifact_links(
    store: ArtifactLinkStore,
    *,
    deadline: float | None = None,
    progress: Callable[[str], None] | None = None,
    memo: ArtifactLinkReconcileMemo | None = None,
    now: float | None = None,
    full_pass_estimate: float | None = None,
) -> _ArtifactLinkReconcileReport:
    """Run the cross-workspace aggregate reconcile and dangling-ref repair.

    The aggregate reconcile writes only machine-local state
    (``~/.sase/projects/<key>/artifact-links.json``), so it needs no commit.
    The rename repair rewrites sidecar ``links/`` index files inside a
    project's plans/research git repos, so its changed paths are committed
    directly here: unlike interactive ``sase artifact doctor --fix``, no
    finalizer runs after this chop to pick up files a fix pass left dirty.

    ``deadline`` is a ``time.monotonic()`` timestamp forwarded to the
    aggregate reconcile and the rename repair. Interactive callers leave
    it unset so the doctor finishes its work instead of deferring.

    *memo* (the hourly chop's persisted per-project state) enables the
    incremental paths and is updated in place; callers without one always
    run the full pass. While the reconcile inputs and the store-backed
    aggregate match what the last complete reconcile left behind, only the
    projected rows are recomputed instead of re-reducing every event store;
    while the dangling-ref set and the sidecar ref heads match a rename scan
    that found nothing, the full-history ``git log -M`` scan is skipped.
    Once :data:`FULL_PASS_INTERVAL_SECONDS` has passed since the last full
    reconcile, everything runs regardless. *now* is a wall-clock time.

    *full_pass_estimate* is how many seconds a full reconcile is expected to
    take. When the inputs turn out to need one and *deadline* leaves less than
    that times a safety margin, nothing runs and the report says how much time
    was left. The check comes after the fingerprint comparison because only
    that comparison knows whether the cheap path applies: a publish earlier in
    the same tick can have changed the inputs a recorded fingerprint vouched
    for. Without an estimate a full pass always starts.
    """

    from sase.artifact_cli.link_health import dangling_and_orphaned_artifact_link_refs
    from sase.sdd._artifact_link_commit import commit_artifact_link_indexes
    from sase.sdd._artifact_link_renames import (
        REPAIRABLE_RENAME_KINDS,
        repair_historical_artifact_renames,
    )

    wall_now = time.time() if now is None else now
    full_due = memo is None or memo.full_pass_due(now=wall_now)
    reconcile_skipped = False
    projection_changed = False
    inputs_fingerprint = None if memo is None else reconcile_input_fingerprint(store)
    if (
        memo is not None
        and not full_due
        and inputs_fingerprint is not None
        and memo.input_fingerprint is not None
        and memo.input_fingerprint
        == combine_reconcile_fingerprint(
            inputs_fingerprint,
            store_backed_rows_digest(store.load_aggregate().get("rows", ())),
        )
    ):
        if progress is not None:
            progress("projection")
        try:
            projection_changed = store.refresh_projected_aggregate_rows(
                deadline=deadline
            )
        except ArtifactLinkAggregateWriteDeferred:
            return _ArtifactLinkReconcileReport(
                skip_diagnostics=(
                    AGGREGATE_WRITE_DEFERRED_DIAGNOSTIC,
                    _RECONCILE_DEFERRED_DIAGNOSTIC,
                ),
                reconcile_skipped=True,
            )
        reconcile_skipped = True
        reconciled: dict[str, Any] = {}
    else:
        if full_pass_estimate is not None and deadline is not None:
            seconds_left = deadline - time.monotonic()
            if seconds_left < full_pass_estimate * _FULL_PASS_ESTIMATE_MARGIN:
                return _ArtifactLinkReconcileReport(
                    short_of_budget_seconds=seconds_left
                )
        if memo is not None:
            memo.input_fingerprint = None
        if progress is not None:
            progress("aggregate")
        reconciled = store.reconcile_aggregate(deadline=deadline)
    reconcile_diagnostics = tuple(
        str(item) for item in reconciled.get("skip_diagnostics", ())
    )
    write_deferred = AGGREGATE_WRITE_DEFERRED_DIAGNOSTIC in reconcile_diagnostics
    if write_deferred or (deadline is not None and time.monotonic() >= deadline):
        skip_diagnostics = tuple(
            dict.fromkeys((*reconcile_diagnostics, _RECONCILE_DEFERRED_DIAGNOSTIC))
        )
        return _ArtifactLinkReconcileReport(
            skip_diagnostics=skip_diagnostics,
            reconcile_skipped=reconcile_skipped,
            projection_changed=projection_changed,
        )
    if memo is not None and not reconcile_skipped and not reconcile_diagnostics:
        memo.input_fingerprint = combine_reconcile_fingerprint(
            inputs_fingerprint,
            store_backed_rows_digest(reconciled.get("rows", ())),
        )
        memo.full_pass_at = wall_now
    if progress is not None:
        progress("dangling_scan")
    refs = dangling_and_orphaned_artifact_link_refs(
        store, kinds=REPAIRABLE_RENAME_KINDS
    )
    refs_fingerprint = (
        None if memo is None else unrepairable_refs_fingerprint(store, refs)
    )
    if (
        memo is not None
        and not full_due
        and refs_fingerprint is not None
        and refs_fingerprint == memo.unrepairable_refs
    ):
        return _ArtifactLinkReconcileReport(
            reconcile_skipped=reconcile_skipped,
            projection_changed=projection_changed,
            rename_scan_skipped=True,
        )
    if progress is not None:
        progress("repair")
    repair = repair_historical_artifact_renames(
        store,
        refs,
        deadline=deadline,
        require_machine_writable=True,
    )
    if memo is not None:
        memo.unrepairable_refs = (
            refs_fingerprint
            if not repair.renames and not repair.deferred_refs
            else None
        )
    if repair.changed_paths:
        if progress is not None:
            progress("commit")
        commit_artifact_link_indexes(
            repair.changed_paths,
            store=store.sdd_store,
            repo_roots=tuple(store.sidecar_roots.values()),
            push_after_commit="async",
            mutation_origin="machine",
        )
    return _ArtifactLinkReconcileReport(
        repaired_renames=len(repair.renames),
        deferred_refs=repair.deferred_refs,
        skip_diagnostics=tuple(
            dict.fromkeys(
                (
                    *reconcile_diagnostics,
                    *(getattr(repair, "skip_diagnostics", ()) or ()),
                )
            )
        ),
        reconcile_skipped=reconcile_skipped,
        projection_changed=projection_changed,
    )


__all__ = [
    "reconcile_and_repair_artifact_links",
    "run_artifact_link_backfill_batch",
    "sweepable_artifact_link_documents",
]
