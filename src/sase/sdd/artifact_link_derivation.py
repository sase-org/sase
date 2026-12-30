"""Host call sites that turn derivation candidates into persisted rows.

Wraps the Textual-free rules in :mod:`sase.artifact_links.derive` with the
store and commit plumbing every call site needs: build validated rows from
candidates, upsert them, and commit through the normal artifact-link store
path in one batch. Every call site is best-effort -- a persistence failure is
reported in the outcome rather than raised, since no caller here (a plan
handoff, an artifact creation, a background sweep) may be broken by a
derivation error.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
import time
from typing import Any

from sase.artifact_links.derive import (
    DerivableDocument,
    DerivedLinkCandidate,
    derive_candidate_links,
)
from sase.artifact_ref_models import ArtifactRefContext
from sase.sdd._artifact_link_former_replay import former_operation_index
from sase.sdd._artifact_link_store_support import (
    is_projected_row,
    validate_artifact_link_row,
)
from sase.sdd.artifact_link_event_publisher import (
    artifact_link_derived_producer_id,
    artifact_link_machine_run_id,
    artifact_link_stable_fact_created_at,
    observation_or_put_event_from_row,
    stable_artifact_link_operation_id,
)
from sase.sdd.artifact_link_store import (
    ARTIFACT_LINK_ROW_SCHEMA_VERSION,
    ArtifactLinkStore,
)


@dataclass(frozen=True)
class _ArtifactLinkDerivationOutcome:
    """Result of one derive-and-persist pass over a set of documents."""

    candidates: int = 0
    persisted: int = 0
    errors: tuple[str, ...] = ()
    deferred: bool = False
    phase_seconds: tuple[tuple[str, float], ...] = ()


@dataclass(frozen=True)
class ArtifactLinkDerivationInputs:
    """Store-scoped facts reused across related derivation passes."""

    known_bead_ids: Collection[str]
    agents_sidecar_root: Path | None
    is_agent_published: Callable[[str], bool]
    task_bead_ids: Collection[str] = ()


def artifact_link_derivation_inputs(
    store: ArtifactLinkStore,
    *,
    known_bead_ids: Collection[str] | None = None,
) -> ArtifactLinkDerivationInputs:
    """Load reusable store-scoped derivation inputs once."""

    context = _artifact_ref_context_for_store(store)
    return ArtifactLinkDerivationInputs(
        known_bead_ids=_known_bead_ids(store)
        if known_bead_ids is None
        else known_bead_ids,
        agents_sidecar_root=_agents_sidecar_root(store),
        is_agent_published=lambda name: _is_agent_published(name, context=context),
    )


def derive_and_persist_artifact_links(
    store: ArtifactLinkStore,
    documents: Sequence[DerivableDocument],
    *,
    created_by: str,
    artifacts_dir: str | Path | None = None,
    derivation_inputs: ArtifactLinkDerivationInputs | None = None,
    mutation_origin: str = "user",
    deadline: float | None = None,
) -> _ArtifactLinkDerivationOutcome:
    """Derive candidate rows for *documents* and persist them via *store*.

    A no-op, including the known-bead-ids read the ``implements`` rule needs,
    when *documents* is empty. Every persisted row is committed together in at
    most one scoped commit rather than one per row.
    """

    if not documents:
        return _ArtifactLinkDerivationOutcome()

    inputs = derivation_inputs or artifact_link_derivation_inputs(store)
    candidates = derive_candidate_links(
        documents,
        known_bead_ids=inputs.known_bead_ids,
        task_bead_ids=inputs.task_bead_ids,
        agents_sidecar_root=inputs.agents_sidecar_root,
        is_agent_published=inputs.is_agent_published,
    )
    return persist_derived_link_candidates(
        store,
        candidates,
        created_by=created_by,
        artifacts_dir=artifacts_dir,
        mutation_origin=mutation_origin,
        deadline=deadline,
    )


def persist_derived_link_candidates(
    store: ArtifactLinkStore,
    candidates: Sequence[DerivedLinkCandidate],
    *,
    created_by: str,
    artifacts_dir: str | Path | None = None,
    mutation_origin: str = "machine",
    deadline: float | None = None,
) -> _ArtifactLinkDerivationOutcome:
    """Persist already-derived candidate rows via *store*."""

    if not candidates:
        return _ArtifactLinkDerivationOutcome()
    from sase.sdd._artifact_link_event_project import (
        BEAD_PROJECTION_DEFERRED_DIAGNOSTIC,
    )

    if deadline is not None and time.monotonic() >= deadline:
        return _ArtifactLinkDerivationOutcome(
            candidates=len(candidates),
            errors=(BEAD_PROJECTION_DEFERRED_DIAGNOSTIC,),
            deferred=True,
        )
    return _persist_derived_link_candidates_as_events(
        store,
        candidates,
        created_by=created_by,
        artifacts_dir=artifacts_dir,
        mutation_origin=mutation_origin,
        deadline=deadline,
    )


def _persist_derived_link_candidates_as_events(
    store: ArtifactLinkStore,
    candidates: Sequence[DerivedLinkCandidate],
    *,
    created_by: str,
    artifacts_dir: str | Path | None,
    mutation_origin: str,
    deadline: float | None,
) -> _ArtifactLinkDerivationOutcome:
    from sase.sdd.artifact_link_outbox import (
        append_artifact_link_outbox_event,
        drain_artifact_link_outbox,
    )

    producer = artifact_link_derived_producer_id()
    created_at = artifact_link_stable_fact_created_at()
    run_id = artifact_link_machine_run_id()
    errors: list[str] = []
    queued_ids: set[str] = set()
    try:
        former_operations = former_operation_index(store)
    except Exception as exc:  # noqa: BLE001 - derivation remains best-effort.
        # Without this index a replay could record the same fact twice.
        return _ArtifactLinkDerivationOutcome(
            candidates=len(candidates), errors=(str(exc),)
        )
    for candidate in candidates:
        row = {
            "schema_version": ARTIFACT_LINK_ROW_SCHEMA_VERSION,
            "source_ref": candidate.source_ref,
            "relation": candidate.relation,
            "target_ref": candidate.target_ref,
            "description": candidate.description,
            "origin": candidate.origin,
            "created_by": producer,
            "created_at": created_at,
            "uses": 1,
        }
        try:
            validated = validate_artifact_link_row(row)
            operation_id_for = partial(_derived_operation_id, validated)
            if former_operations.holds(operation_id_for):
                continue
            operation_id = operation_id_for(store.project_key)
            event = observation_or_put_event_from_row(
                validated,
                project_key=store.project_key,
                operation_id=operation_id,
            )
            append_artifact_link_outbox_event(
                project_key=store.project_key,
                agent_name=producer,
                run_id=run_id,
                event=event,
            )
            queued_ids.add(operation_id)
        except (RuntimeError, TypeError, ValueError) as exc:
            errors.append(
                f"{candidate.source_ref} {candidate.relation} "
                f"{candidate.target_ref}: {exc}"
            )

    deferred = False
    phase_seconds: tuple[tuple[str, float], ...] = ()
    if queued_ids:
        try:
            report = drain_artifact_link_outbox(
                store=store,
                agent_name=producer,
                push_after_commit="async",
                deadline=deadline,
            )
            errors.extend(report.skip_diagnostics)
            if report.publication_error:
                errors.append(report.publication_error)
            deferred = report.deferred
            phase_seconds = tuple(
                (
                    f"persist.{name.removeprefix('publish.')}",
                    seconds,
                )
                for name, seconds in getattr(report, "phase_seconds", ()) or ()
                if name.startswith("publish.")
            )
        except Exception as exc:  # noqa: BLE001 - derivation remains best-effort.
            errors.append(str(exc))

    durable_keys = _stored_link_keys(store)
    persisted = sum(
        1 for candidate in candidates if _candidate_key(candidate) in durable_keys
    )
    return _ArtifactLinkDerivationOutcome(
        candidates=len(candidates),
        persisted=persisted,
        errors=tuple(errors),
        deferred=deferred,
        phase_seconds=phase_seconds,
    )


def _derived_operation_id(row: Mapping[str, Any], project_key: str) -> str:
    return stable_artifact_link_operation_id(
        "derived",
        project_key,
        row["source_ref"],
        row["relation"],
        row["target_ref"],
        row["description"],
        row["origin"],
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


def _known_bead_ids(store: ArtifactLinkStore) -> frozenset[str]:
    if store.sdd_store is None:
        return frozenset()
    from sase.bead_pages.links import known_bead_ids_for_store

    return known_bead_ids_for_store(store.sdd_store) or frozenset()


_PUBLISHED_AGENT_STATUSES = frozenset({"exact", "drifted", "vcs_backed"})


def _agents_sidecar_root(store: ArtifactLinkStore) -> Path | None:
    if store.sdd_store is None:
        return None
    from sase.sdd.store import AGENTS_SIDECAR_ROLE

    try:
        root = store.sdd_store.kind_root(AGENTS_SIDECAR_ROLE)
    except Exception:  # noqa: BLE001 - no agents sidecar, no candidates.
        return None
    return root if root.is_dir() else None


def _is_agent_published(
    agent_name: str, *, context: ArtifactRefContext | None = None
) -> bool:
    try:
        from sase.artifact_cli.references import resolve_cli_reference

        result = resolve_cli_reference(f"agent:{agent_name}", context=context)
    except Exception:  # noqa: BLE001 - unresolved agents contribute no candidate.
        return False
    return result.resolution.status in _PUBLISHED_AGENT_STATUSES


def _artifact_ref_context_for_store(
    store: ArtifactLinkStore,
) -> ArtifactRefContext | None:
    if store.sdd_store is None:
        return None
    try:
        from sase.artifact_ref_context import artifact_ref_context
        from sase.workspace_provider import find_marker_from_cwd
    except Exception:  # noqa: BLE001 - fall back to cwd-based resolution.
        return None
    roots = (store.sdd_store.repo_root, *store.sidecar_roots.values())
    for root in roots:
        try:
            found = find_marker_from_cwd(str(root))
        except Exception:  # noqa: BLE001 - try the next visible root.
            continue
        if found is None:
            continue
        workspace_root, marker = found
        workspace_num = marker.workspace_num if marker.workspace_num > 0 else 1
        try:
            return artifact_ref_context(
                workspace_root,
                workspace_num,
                project=store.project_key,
            )
        except Exception:  # noqa: BLE001 - fall back to cwd-based resolution.
            return None
    return None


__all__ = [
    "ArtifactLinkDerivationInputs",
    "artifact_link_derivation_inputs",
    "derive_and_persist_artifact_links",
    "persist_derived_link_candidates",
]
