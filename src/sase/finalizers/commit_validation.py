"""State and result validation for the built-in commit finalizer.

Commit protection reads ``finalizer_baseline.json`` through the same canonical
record loader as model-visible provenance. That keeps the protected-path view
and the declaration evidence view from making contradictory ownership claims
for the same normalized repository path.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import json
import logging
from pathlib import Path
from typing import Any

from sase.commit_methods import proposal_requested
from sase.core.finalizer_wire import (
    FinalizerContextWire,
    FinalizerAttemptWire,
    FinalizerOutcomeEvidenceWire,
)
from sase.finalizers.commit_repair import (
    load_commit_results as _load_commit_results,
    new_commit_markers as _new_commit_markers,
)
from sase.finalizers.commit_repair_markers import marker_evidence, verified_proposal
from sase.finalizers.declaration_store import repository_obligation_id
from sase.finalizers.commit_types import (
    BuiltinCommitFinalizerError,
    failed_result as _failed_result,
)
from sase.finalizers.reconciliation import PreparedCommitDirtyState
from sase.llm_provider.commit_finalizer_baseline import (
    BASELINE_FILENAME,
    FinalizerBaselineRecord,
    load_finalizer_baseline_records,
)
from sase.llm_provider.commit_finalizer_git import (
    discarded_dirty_work_evidence,
    discarded_dirty_work_message,
    git_changed_files,
    normalize_path,
    split_pre_existing_changed_files,
)
from sase.llm_provider.commit_finalizer_raw_commits import (
    RawCommitRepo,
    unrecorded_local_commits,
)
from sase.llm_provider.commit_finalizer_remote_baseline import (
    RemoteBaselineMissing,
    ensure_managed_remote_baseline,
    in_scope_repo_paths,
)
from sase.llm_provider.commit_finalizer_types import DirtyRepo, DirtyState
from sase.llm_provider.types import InvokeResult

_logger = logging.getLogger(__name__)


def raise_if_unpublished_machine_state(
    state: PreparedCommitDirtyState,
    *,
    instance_id: str,
    invoke_result: InvokeResult,
    attempts: Sequence[FinalizerAttemptWire] = (),
    evidence: Sequence[FinalizerOutcomeEvidenceWire] = (),
) -> None:
    if state.bead_publication_error is not None:
        result = _failed_result(
            instance_id,
            "bead_state_unpublished",
            state.bead_publication_error,
            attempts=attempts,
            evidence=evidence,
        )
        raise BuiltinCommitFinalizerError(
            state.bead_publication_error,
            result=result,
            invoke_result=invoke_result,
        )
    if state.artifact_link_publication_error is None:
        return
    result = _failed_result(
        instance_id,
        "artifact_links_unpublished",
        state.artifact_link_publication_error,
        attempts=attempts,
        evidence=evidence,
    )
    raise BuiltinCommitFinalizerError(
        state.artifact_link_publication_error,
        result=result,
        invoke_result=invoke_result,
    )


def raise_if_remote_baseline_missing(
    project_dir: str,
    artifacts: Path | None,
    *,
    instance_id: str,
    invoke_result: InvokeResult,
    attempts: Sequence[FinalizerAttemptWire] = (),
    evidence: Sequence[FinalizerOutcomeEvidenceWire] = (),
) -> None:
    """Fail when a managed checkout still has no remote tracking ref.

    Restores a missing origin first. If the tracking ref still does not
    resolve, the commit instance fails with ``remote_baseline_missing``
    instead of treating "no remote" as "nothing to push".
    """

    for path in in_scope_repo_paths(project_dir, artifacts):
        try:
            ensure_managed_remote_baseline(
                path,
                project_dir=project_dir,
                artifact_root=artifacts,
            )
        except RemoteBaselineMissing as exc:
            message_text = (
                f"remote baseline missing for managed checkout {exc.repo_path}"
            )
            result = _failed_result(
                instance_id,
                "remote_baseline_missing",
                message_text,
                attempts=attempts,
                evidence=evidence,
            )
            raise BuiltinCommitFinalizerError(
                message_text,
                result=result,
                invoke_result=invoke_result,
            ) from exc


def raise_if_unpublished_local_commits(
    artifacts: Path | None,
    *,
    instance_id: str,
    invoke_result: InvokeResult,
    attempts: Sequence[FinalizerAttemptWire] = (),
    evidence: Sequence[FinalizerOutcomeEvidenceWire] = (),
) -> None:
    """Fail when raw local commits exist only outside the host commit path.

    An agent's raw ``git commit`` leaves a clean tree, so dirty-state
    discovery never sees it. Any unrecorded local-only commit remaining in a
    main, sibling, opened linked, or opened external repo at execution time
    fails the commit instance with the non-retryable
    ``unpublished_local_commits`` diagnostic instead of reporting success.
    The workspace is held and the user is notified through the normal
    failure path.
    """

    findings = unrecorded_local_commits(artifacts)
    if not findings:
        return
    message_text = _unpublished_local_commits_message(findings)
    result = _failed_result(
        instance_id,
        "unpublished_local_commits",
        message_text,
        attempts=attempts,
        evidence=evidence,
    )
    raise BuiltinCommitFinalizerError(
        message_text,
        result=result,
        invoke_result=invoke_result,
    )


def _unpublished_local_commits_message(
    findings: Sequence[RawCommitRepo],
) -> str:
    """Explain unrecorded local commits and how to restore or publish them."""

    lines = [
        "commit finalizer found local commits that were created outside the "
        "host commit path and exist only locally; refusing to report success:",
    ]
    for finding in findings:
        lines.append(f"{finding.kind}:{finding.name} at {finding.path}")
        for commit in finding.commits:
            lines.append(f"  {commit.sha} {commit.subject}".rstrip())
        lines.append(
            f"  restore: git -C {finding.path} push "
            f"or git -C {finding.path} reset --soft {finding.baseline_head}"
        )
    return "\n".join(lines)


def protected_baseline_paths(
    artifacts: Path | None,
    repo_path: str,
    *,
    get_changed_files: Callable[[str], list[str]],
) -> tuple[str, ...]:
    if artifacts is None:
        return ()
    baseline = _load_baseline_fingerprints(artifacts, repo_path)
    if not baseline:
        return ()
    changed = get_changed_files(repo_path)
    _still, pre_existing = split_pre_existing_changed_files(
        repo_path,
        changed,
        baseline,
    )
    return tuple(sorted(pre_existing))


def _load_baseline_fingerprints(
    artifacts: Path,
    repo_path: str,
) -> dict[str, tuple[str, str | None]]:
    normalized_repo = normalize_path(repo_path)
    records = load_finalizer_baseline_records(artifacts)
    if records is None:
        return _read_legacy_baseline(artifacts, normalized_repo)
    record = _record_for_path(records, normalized_repo)
    return dict(record.fingerprints) if record is not None else {}


def protected_baseline_record(
    artifacts: Path | None,
    repo_path: str,
) -> FinalizerBaselineRecord | None:
    """Return the canonical baseline record protecting *repo_path*, if any.

    Used to explain, not just enforce, protection: a refused dispatch names
    the record's ``scope``, ``repo_id``, and ``captured_at`` so an operator
    does not have to reconstruct the exclude from source.
    """
    if artifacts is None:
        return None
    records = load_finalizer_baseline_records(artifacts)
    if records is None:
        return None
    return _record_for_path(records, normalize_path(repo_path))


def _record_for_path(
    records: Sequence[FinalizerBaselineRecord],
    normalized_repo: str,
) -> FinalizerBaselineRecord | None:
    for record in records:
        if record.path == normalized_repo:
            return record
    return None


def protection_exhausted_message(
    repo: DirtyRepo,
    protected: Sequence[str],
    record: FinalizerBaselineRecord | None,
) -> str:
    """Explain why every changed path in *repo* is already protected."""
    lines = [
        f"sase stitch create was not run for {repo.name}: protection already "
        "excludes every changed path in this repository, so the commit is "
        "guaranteed to fail with nothing staged.",
        f"protected paths: {', '.join(sorted(protected))}",
    ]
    if record is not None:
        lines.append(
            "protected by baseline record "
            f"repo_id={record.repo_id!r} scope={record.scope!r} "
            f"captured_at={record.captured_at or 'unknown'}"
        )
    else:
        lines.append("no baseline record could be located to explain the protection")
    lines.append(
        "Submit a deferral with reason 'protected_paths' for this repository "
        "instead of a commit action."
    )
    return "\n".join(lines)


def _read_legacy_baseline(
    artifacts: Path,
    normalized_repo: str,
) -> dict[str, tuple[str, str | None]]:
    try:
        payload = json.loads(
            (artifacts / BASELINE_FILENAME).read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, Mapping):
        return {}
    raw = payload.get(normalized_repo)
    return _normalize_fingerprints(raw) if isinstance(raw, Mapping) else {}


def _normalize_fingerprints(
    raw: Mapping[str, Any],
) -> dict[str, tuple[str, str | None]]:
    normalized: dict[str, tuple[str, str | None]] = {}
    for path, value in raw.items():
        if (
            isinstance(path, str)
            and isinstance(value, list)
            and len(value) == 2
            and isinstance(value[0], str)
            and (value[1] is None or isinstance(value[1], str))
        ):
            normalized[path] = (value[0], value[1])
    return normalized


def _unexpected_remaining_paths(
    repo_path: str,
    protected: Sequence[str],
    *,
    get_changed_files: Callable[[str], list[str]],
) -> list[str]:
    protected_set = set(protected)
    return [path for path in get_changed_files(repo_path) if path not in protected_set]


def resolve_protected_baseline_paths(
    artifacts: Path | None, repo_path: str
) -> tuple[str, ...]:
    """``protected_baseline_paths`` bound to the real git changed-files source."""
    return protected_baseline_paths(
        artifacts,
        repo_path,
        get_changed_files=git_changed_files,
    )


def resolve_unexpected_remaining_paths(
    repo_path: str, protected: Sequence[str]
) -> list[str]:
    """``_unexpected_remaining_paths`` bound to the real git changed-files source."""
    return _unexpected_remaining_paths(
        repo_path,
        protected,
        get_changed_files=git_changed_files,
    )


def _marker_commit_sha(marker: Mapping[str, Any]) -> str | None:
    for key in ("commit_sha", "result"):
        value = marker.get(key)
        if isinstance(value, str) and value.strip() and not value.startswith("http"):
            return value
    return None


def reconcile_commit_file_hooks(
    repo: DirtyRepo,
    marker: Mapping[str, Any],
    *,
    workspace_dir: str,
) -> None:
    """Ensure the deterministic commit batch exists after a verified marker."""
    try:
        from sase.agent.identity import resolve_local_agent_name
        from sase.file_hooks.producer import reconcile_commit_file_hooks

        sidecar_role = repo.name if repo.kind == "sdd" else None
        reconcile_commit_file_hooks(
            repo_root=repo.path,
            commit_sha=_marker_commit_sha(marker),
            workspace_dir=workspace_dir,
            sidecar_role=sidecar_role,
            agent_name=resolve_local_agent_name(),
        )
    except Exception:
        _logger.warning(
            "File-hook finalizer reconciliation failed; continuing",
            exc_info=True,
        )


def reject_discarded_dirty_work(
    before: DirtyState,
    after: DirtyState,
    *,
    fingerprint_before: tuple[tuple[str, str, tuple[str, ...]], ...],
    artifacts: Path | None,
    project_dir: str,
    instance_id: str,
    attempts: Sequence[FinalizerAttemptWire],
    evidence: Sequence[FinalizerOutcomeEvidenceWire],
    invoke_result: InvokeResult,
    ledger_before: Sequence[Mapping[str, Any]],
    accepted_context: FinalizerContextWire | None = None,
) -> list[FinalizerOutcomeEvidenceWire]:
    """Fail when repos went clean without an attributable commit or verified diff.

    *fingerprint_before* must be captured when *before* was scanned. A lazy
    capture compares HEAD with itself and disables the shared-clone exemption.
    """
    discarded = discarded_dirty_work_evidence(
        before,
        after,
        fingerprint_before=fingerprint_before,
        artifacts_dir=str(artifacts) if artifacts is not None else None,
    )
    commit_results = _load_commit_results(artifacts)
    proven = {
        normalize_path(str(marker.get("cwd", "")))
        for marker in _new_commit_markers(ledger_before, commit_results)
        if marker.get("cwd") and marker.get("method") != "create_proposal"
    }
    saved: list[FinalizerOutcomeEvidenceWire] = []
    if proposal_requested() and accepted_context is not None:
        digests = {o.obligation_id: o.digest for o in accepted_context.obligations}
        remaining_paths = {repo.path for repo in after.repos}
        for repo in before.repos:
            if repo.kind == "sdd" or repo.path in remaining_paths:
                continue
            digest = digests.get(repository_obligation_id(repo))
            marker = verified_proposal(
                commit_results,
                cwd=repo.path,
                run_id=accepted_context.run_id,
                repo_name=repo.name,
                repository_digest=digest,
            )
            if digest and marker is not None:
                proven.add(normalize_path(repo.path))
                saved.extend(marker_evidence(marker))
    proven.update(
        normalize_path(str(marker.get("cwd", "")))
        for marker in commit_results
        if marker.get("cwd")
        and marker.get("method") != "create_proposal"
        and marker.get("pushed") is False
    )
    remaining = tuple(
        item for item in discarded if normalize_path(item.repo_path) not in proven
    )
    if not remaining:
        return saved
    message_text = discarded_dirty_work_message(remaining)
    result = _failed_result(
        instance_id,
        "dirty_work_discarded",
        message_text,
        attempts=attempts,
        evidence=evidence,
    )
    raise BuiltinCommitFinalizerError(
        message_text,
        result=result,
        invoke_result=invoke_result,
    )
