"""Model-visible commit declaration policy and bounded repository evidence."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.commit_methods import proposal_requested
from sase.core.finalizer_wire import (
    FINALIZER_DEFERRAL_REASONS,
    FinalizerContextWire,
    FinalizerObligationWire,
)
from sase.finalizers.baseline_capture_failures import baseline_capture_failures
from sase.finalizers.commit_validation import protected_baseline_paths
from sase.finalizers.declaration_recovery_evidence import (
    MAX_PATHS_PER_REPO,
    MAX_TOOL_CALL_PATHS,
    direct_written_paths,
    written_paths_from_tool_calls,
)
from sase.finalizers.declaration_store import HostRepositoryRecord
from sase.llm_provider.commit_finalizer_baseline import (
    DirtyBaseline,
    load_dirty_baseline,
)
from sase.llm_provider.commit_finalizer_git import (
    git_changed_files,
    normalize_path,
    split_pre_existing_changed_files,
)
from sase.llm_provider.commit_finalizer_raw_commits import AbsorbedRawCommits

if TYPE_CHECKING:
    from sase.finalizers.prepared_coverage import PreparedStarterCoverage

COMMIT_DECLARATION_RULE = (
    "SASE agents work in ephemeral numbered workspace clones, so uncommitted "
    "work is lost work. The host commits your turn's work by default and does "
    "not need the user to ask. Deferral is a safety valve for a tree that must "
    "not be committed, not the polite default."
)

_PROVENANCE_ALREADY_DIRTY = "already_dirty_at_run_start"
_PROVENANCE_CHANGED = "changed_since_run_start"
_PROVENANCE_NEW = "new_since_run_start"
_PROVENANCE_UNKNOWN = "provenance_unknown"


def omitted_submission_guidance(context: FinalizerContextWire) -> str:
    """Return the one-sentence guidance for a context that needs no submission."""

    handoff = context.handoff
    if handoff is not None and handoff.prepared_intent_ref:
        return (
            "the staged verification monitor commits these repositories with "
            "the sealed intent's messages and bead_action when it passes; "
            "a failure launches a recovery successor that inherits the work"
        )
    if handoff is not None:
        from sase.finalizers.commit_carry import carry_action_allowed_for_handoff

        if carry_action_allowed_for_handoff(handoff):
            return (
                "omission carries these dirty repositories into the inheriting "
                "successor uncommitted"
            )
    has_repositories = any(
        obligation.kind == "repository" for obligation in context.obligations
    )
    if not has_repositories:
        return "there is nothing to declare"
    return "no declaration is required"


def build_commit_declaration_context(
    *,
    root: Path,
    context: FinalizerContextWire,
    host_records: Sequence[HostRepositoryRecord],
    absorbed_raw_commits: Sequence[AbsorbedRawCommits] = (),
    prepared_coverage: PreparedStarterCoverage | None = None,
) -> dict[str, Any]:
    """Return model-visible guidance for authoring commit declarations."""
    from sase.finalizers.commit_carry import carry_action_allowed_for_handoff

    records_by_id = {record.obligation_id: record for record in host_records}
    baseline = load_dirty_baseline(root)
    uncaptured = baseline_capture_failures(root, baseline)
    written_paths = written_paths_from_tool_calls(root)
    payload: dict[str, Any] = {
        "rule": COMMIT_DECLARATION_RULE,
        "default_action": "commit",
        "allowed_repository_actions": [
            "commit",
            *(["carry"] if carry_action_allowed_for_handoff(context.handoff) else []),
        ],
        "deferral": {
            "purpose": (
                "Use a typed deferral only when the repository tree itself "
                "must not be committed. The host adjudicates deferrals at "
                "submit time."
            ),
            "reasons": list(FINALIZER_DEFERRAL_REASONS),
        },
        "repository_evidence": [
            _repository_evidence(
                obligation,
                record=records_by_id.get(obligation.obligation_id),
                root=root,
                baseline=baseline,
                uncaptured=uncaptured,
                written_paths=written_paths,
            )
            for obligation in context.obligations
            if obligation.kind == "repository"
        ],
        "absorbed_raw_commits": [
            _absorbed_raw_commits_entry(absorbed) for absorbed in absorbed_raw_commits
        ],
    }
    carried_repo_ids = [
        obligation.obligation_id
        for obligation in context.obligations
        if obligation.kind == "repository"
    ]
    commit_submission_omitted = any(
        requirement.trigger == "dirty_repository"
        and not requirement.submission_required
        for requirement in context.requirements
    )
    if (
        context.handoff is not None
        and context.handoff.carry_allowed
        and commit_submission_omitted
        and carried_repo_ids
    ):
        payload.update(
            {
                "omitted_submission_default": "carry",
                "carried_repo_ids": carried_repo_ids,
                "omitted_submission_rule": (
                    "Omitting this declaration carries these dirty repositories "
                    "into the inheriting handoff uncommitted. An explicit `commit` "
                    "declaration is still allowed and is required when the staged "
                    "gate's option commands or successor need committed source."
                ),
            }
        )
    if context.handoff is not None:
        handoff = context.handoff
        payload["handoff"] = {
            "kind": handoff.kind,
            "staged_ref": handoff.staged_ref,
            "successor_workspace": handoff.successor_workspace,
            "carry_allowed": handoff.carry_allowed,
            **(
                {"prepared_intent_ref": handoff.prepared_intent_ref}
                if handoff.prepared_intent_ref is not None
                else {}
            ),
        }
    if (
        prepared_coverage is not None
        and context.handoff is not None
        and context.handoff.prepared_intent_ref is not None
    ):
        payload["prepared_coverage"] = {
            "eligible": prepared_coverage.eligible,
            "covered_repository_ids": list(prepared_coverage.covered_repository_ids),
            "reason": prepared_coverage.reason,
        }
    if (
        prepared_coverage is not None
        and prepared_coverage.eligible
        and context.handoff is not None
        and context.handoff.prepared_intent_ref is not None
        and commit_submission_omitted
        and list(prepared_coverage.covered_repository_ids)
    ):
        payload.update(
            {
                "omitted_submission_default": "prepared_completion",
                "covered_repo_ids": list(prepared_coverage.covered_repository_ids),
                "omitted_submission_rule": (
                    "Do not run `sase final submit`; "
                    f"{omitted_submission_guidance(context)}; end the turn now."
                ),
            }
        )
    if proposal_requested():
        payload["rule"] = (
            "Use the commit decision to save a diff for each code repository. "
            "The host commits sidecars and leaves any assigned bead unchanged."
        )
    elif context.assigned_bead is not None:
        payload["assigned_bead"] = {
            "bead_id": context.assigned_bead.bead_id,
            "primary_repo_id": context.assigned_bead.primary_repo_obligation_id,
            "required_repository_decision_field": "bead_action",
            "allowed_actions": ["keep", "close"],
            "close_policy": (
                "Use close only for the primary repository decision after the "
                "assigned bead is fully complete and verified; use keep for "
                "intermediate commits and deferrals. A check failure that "
                "reproduces identically on the clean base tree is outside the "
                "bead's scope and never by itself justifies keep."
            ),
        }
    return payload


def _absorbed_raw_commits_entry(absorbed: AbsorbedRawCommits) -> dict[str, Any]:
    """Render one absorbed raw chain for the context payload."""

    display = (
        absorbed.name if absorbed.kind == "main" else f"{absorbed.kind}:{absorbed.name}"
    )
    return {
        "repo": display,
        "path": absorbed.path,
        "commits": [
            {"sha": commit.sha, "subject": commit.subject}
            for commit in absorbed.commits
        ],
        "recovery_ref": absorbed.recovery_ref,
        "reset_target": absorbed.reset_target,
    }


def _repository_evidence(
    obligation: FinalizerObligationWire,
    *,
    record: HostRepositoryRecord | None,
    root: Path,
    baseline: DirtyBaseline | None,
    uncaptured: Collection[str],
    written_paths: tuple[str, ...],
) -> dict[str, Any]:
    paths = tuple(obligation.paths)
    run_written = direct_written_paths(
        repo_path=record.path if record is not None else None,
        written_paths=written_paths,
        named_paths=paths,
    )
    protected = _protected_paths(
        root=root,
        repo_path=record.path if record is not None else None,
        obligation_paths=paths,
    )
    provenance = _path_provenance_by_path(
        repo_path=record.path if record is not None else None,
        paths=paths,
        baseline=baseline,
        uncaptured=uncaptured,
    )
    already_dirty = tuple(
        path for path in paths if provenance.get(path) == _PROVENANCE_ALREADY_DIRTY
    )
    full_path_count = _full_path_count(record, paths)
    capped_paths, omitted_paths = _cap(
        paths,
        MAX_PATHS_PER_REPO,
        total_count=full_path_count,
    )
    capped_written, omitted_written = _cap(run_written, MAX_TOOL_CALL_PATHS)
    capped_dirty, omitted_dirty = _cap(already_dirty, MAX_PATHS_PER_REPO)
    capped_protected, omitted_protected = _cap(protected, MAX_PATHS_PER_REPO)

    payload: dict[str, Any] = {
        "repo_id": obligation.obligation_id,
        "display_name": obligation.display_name or obligation.obligation_id,
        "paths": [
            {
                "path": path,
                "provenance": provenance.get(path, _PROVENANCE_UNKNOWN),
                "written_by_this_run": path in set(run_written),
                "protected": path in set(protected),
            }
            for path in capped_paths
        ],
        "run_written_paths": list(capped_written),
        "already_dirty_at_run_start_paths": list(capped_dirty),
        "protected_paths": list(capped_protected),
    }
    _add_omitted(payload, "omitted_path_count", omitted_paths)
    _add_omitted(payload, "omitted_run_written_path_count", omitted_written)
    _add_omitted(payload, "omitted_already_dirty_path_count", omitted_dirty)
    _add_omitted(payload, "omitted_protected_path_count", omitted_protected)
    return payload


def _path_provenance_by_path(
    *,
    repo_path: str | None,
    paths: tuple[str, ...],
    baseline: DirtyBaseline | None,
    uncaptured: Collection[str],
) -> dict[str, str]:
    if baseline is None or repo_path is None:
        return dict.fromkeys(paths, _PROVENANCE_UNKNOWN)
    normalized_repo = normalize_path(repo_path)
    if normalized_repo in uncaptured:
        return dict.fromkeys(paths, _PROVENANCE_UNKNOWN)
    fingerprints = baseline.get(normalized_repo)
    if fingerprints is None:
        return dict.fromkeys(paths, _PROVENANCE_NEW)

    _run_owned, pre_existing = split_pre_existing_changed_files(
        repo_path,
        list(paths),
        fingerprints,
    )
    pre_existing_set = set(pre_existing)
    return {
        path: (
            _PROVENANCE_ALREADY_DIRTY
            if path in pre_existing_set
            else (_PROVENANCE_CHANGED if path in fingerprints else _PROVENANCE_NEW)
        )
        for path in paths
    }


def _protected_paths(
    *,
    root: Path,
    repo_path: str | None,
    obligation_paths: tuple[str, ...],
) -> tuple[str, ...]:
    if repo_path is None:
        return ()
    protected = set(
        protected_baseline_paths(
            root,
            repo_path,
            get_changed_files=git_changed_files,
        )
    )
    return tuple(path for path in obligation_paths if path in protected)


def _full_path_count(
    record: HostRepositoryRecord | None,
    paths: tuple[str, ...],
) -> int:
    if record is not None and record.path_count is not None:
        return max(record.path_count, len(paths))
    return len(paths)


def _cap(
    paths: tuple[str, ...],
    limit: int,
    *,
    total_count: int | None = None,
) -> tuple[tuple[str, ...], int]:
    capped = paths[:limit]
    return capped, (total_count or len(paths)) - len(capped)


def _add_omitted(payload: dict[str, Any], key: str, count: int) -> None:
    if count > 0:
        payload[key] = count


__all__ = [
    "COMMIT_DECLARATION_RULE",
    "build_commit_declaration_context",
    "omitted_submission_guidance",
]
