"""Orchestration for synchronizing agents sidecars across projects."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from sase.agent.names._registry import name_registry_load_session
from sase.agents_sync.git import GitRunner, run_git
from sase.agents_sync.git_sync_ops import (
    DEFAULT_SYNC_LOCK_TIMEOUT_SECONDS,
    abort_agents_rebase,
    agents_ahead_count,
    agents_git_dir,
    agents_git_error,
    bounded_agents_lock,
    clean_agents_payload_worktree,
    coerce_owner as _coerce_owner,
    commit_agents_payload_if_dirty,
    configured_agents_lock_timeout,
    drop_unacknowledged_agents_commit,
    ensure_agents_clone,
    is_agents_non_fast_forward,
    pull_agents_rebase,
)
from sase.agents_sync.git_sync_transaction import (
    clean_publication_worktree,
    sync_project_locked,
)
from sase.agents_sync.inventory import build_project_hood_inventory
from sase.agents_sync.models import (
    ExportCounts,
    ProjectTarget,
    SyncOutcome,
)
from sase.agents_sync.prompt_archive.deferred import (
    DeferredPromptRestoreFailure,
    restore_deferred_prompt_archives,
)
from sase.agents_sync.publication import reconcile_agent_hoods
from sase.agents_sync.publication_outbox_models import PUBLICATION_SCOPE_LINKED
from sase.agents_sync.targets import resolve_sync_targets
from sase.config import require_agent_owner_identity
from sase.core.agent_identity_facade import (
    AgentIdentitySnapshot,
    AgentOwnerIdentity,
)


def sync_agents(
    projects: Sequence[str] = (),
    *,
    git_runner: GitRunner = run_git,
    lock_timeout_seconds: float | None = None,
    retry_quarantined: bool = False,
    retry_retired: bool = False,
    drop_retired: bool = False,
    retry_limit: int | None = None,
    retry_error_classes: Sequence[str] = (),
    retry_key: tuple[str, str] | None = None,
) -> tuple[SyncOutcome, ...]:
    """Synchronize every selected project without cross-project fail-fast."""

    if retry_limit is not None:
        return _sync_bounded_publication_retries(
            projects,
            retry_limit=retry_limit,
            retry_error_classes=retry_error_classes,
            retry_quarantined=retry_quarantined,
            retry_retired=retry_retired,
            retry_key=retry_key,
        )
    if retry_error_classes:
        raise ValueError("retry_error_classes requires retry_limit")
    if retry_key is not None:
        raise ValueError("retry_key requires retry_limit")

    selection = resolve_sync_targets(projects)
    outcomes = list(selection.outcomes)
    try:
        owner = require_agent_owner_identity()
    except (RuntimeError, ValueError) as exc:
        outcomes.extend(
            SyncOutcome(
                target.project_key,
                target.project,
                error=f"owner identity is not configured: {exc}",
            )
            for target in selection.targets
        )
        return tuple(sorted(outcomes, key=lambda item: item.project_key))

    timeout = (
        configured_agents_lock_timeout()
        if lock_timeout_seconds is None
        else max(lock_timeout_seconds, 0.0)
    )
    for target in selection.targets:
        pending_publications: tuple[Any, ...] = ()
        try:
            from sase.agents_sync.publication_outbox import (
                acknowledge_agent_publications,
                configured_publication_max_attempts,
                drop_terminal_agent_publications,
                list_agent_publications,
                park_agent_publications,
                publication_quarantine_diagnostics,
                revive_agent_publications,
                update_agent_publications,
            )
            from sase.agents_sync.referenced_by_outbox import (
                clear_quarantined_referenced_by_requests,
                drop_terminal_referenced_by_requests,
                referenced_by_quarantine_diagnostics,
            )
            from sase.agents_sync.referenced_by_publication import (
                drain_referenced_by_requests,
            )

            retry_diagnostics: tuple[str, ...] = ()
            if retry_retired or retry_quarantined:
                _revived, retry_diagnostics = revive_agent_publications(
                    target.project_key,
                    retry_retired=retry_retired,
                    retry_quarantined=retry_quarantined,
                )
            if retry_quarantined:
                clear_quarantined_referenced_by_requests(target.project_key)
            drop_diagnostics: tuple[str, ...] = ()
            if drop_retired:
                drop_diagnostics = (
                    *_dropped_publication_diagnostics(
                        drop_terminal_agent_publications(target.project_key)
                    ),
                    *_dropped_referenced_by_diagnostics(
                        drop_terminal_referenced_by_requests(target.project_key)
                    ),
                )
            pending_publications = list_agent_publications(
                target.project_key,
                include_quarantined=False,
            )
            deferred_prompts = _DeferredPromptWork(requests=pending_publications)
            outcome = _sync_project(
                target,
                owner,
                git_runner=git_runner,
                lock_timeout_seconds=timeout,
                deferred_prompts=deferred_prompts,
            )
            if outcome.ok and outcome.skip_reason is None and pending_publications:
                from sase.agents_sync.publication_completion import (
                    publication_refusal_message,
                    publication_request_completion,
                )
                from sase.agents_sync.publication_snapshot import (
                    settlement_error_for_withheld_request,
                )

                prompt_failures = deferred_prompts.failures
                refusals: dict[tuple[str, str], str] = {}
                materialized_list: list[Any] = []
                for item in pending_publications:
                    if item.logical_key in prompt_failures:
                        continue
                    if (
                        settlement_error_for_withheld_request(
                            global_agent=item.global_agent,
                            local_hood=item.local_hood,
                            withheld_runs=outcome.withheld_runs,
                            withheld_hoods=outcome.withheld_hoods,
                        )
                        is not None
                    ):
                        continue
                    decision = publication_request_completion(target, item, owner)
                    if decision.fulfilled:
                        materialized_list.append(item)
                    else:
                        refusals[item.logical_key] = publication_refusal_message(
                            item, decision
                        )
                materialized = tuple(materialized_list)
                if materialized:
                    acknowledge_agent_publications(
                        target.project_key,
                        (item.logical_key for item in materialized),
                    )
                park_reasons: dict[tuple[str, str], str] = {}
                for item in pending_publications:
                    if item in materialized:
                        continue
                    # A prompt archive that could not be rebuilt is a transient
                    # failure of a recoverable request, so it stays retryable
                    # instead of being retired as unpublishable. Withheld and
                    # uncharged prompt-protection rows park instead of retrying
                    # every pass; they are excluded from selection until the
                    # Rust recheck predicate says they are due. A terminal
                    # unrecoverable prompt instead retires with an audit
                    # record: it stops retries, releases pool protection, and
                    # never counts as success.
                    withheld_error = settlement_error_for_withheld_request(
                        global_agent=item.global_agent,
                        local_hood=item.local_hood,
                        withheld_runs=outcome.withheld_runs,
                        withheld_hoods=outcome.withheld_hoods,
                    )
                    prompt_failure = prompt_failures.get(item.logical_key)
                    if withheld_error is not None:
                        park_reasons[item.logical_key] = withheld_error
                        continue
                    if prompt_failure is not None:
                        if prompt_failure.pending:
                            continue
                        from sase.agents_sync.prompt_archive.protection import (
                            should_charge_prompt_protection_failure,
                        )

                        error = prompt_failure.message
                        charge = should_charge_prompt_protection_failure(error)
                        if not charge:
                            park_reasons[item.logical_key] = error
                            continue
                        terminal_failure = prompt_failure.terminal
                    else:
                        error = refusals[item.logical_key]
                        charge = True
                        terminal_failure = False
                    updated = update_agent_publications(
                        target.project_key,
                        (item.logical_key,),
                        error=error,
                        increment_attempts=charge,
                        quarantine_threshold=(
                            configured_publication_max_attempts()
                            if charge and not terminal_failure
                            else None
                        ),
                        terminal_reason=(
                            error
                            if terminal_failure or prompt_failure is None
                            else None
                        ),
                    )
                    if terminal_failure:
                        from sase.agents_sync.prompt_archive.terminal import (
                            record_terminal_prompt_transition,
                        )

                        retired = next(
                            (
                                row
                                for row in updated
                                if row.logical_key == item.logical_key
                            ),
                            None,
                        )
                        if retired is not None:
                            record_terminal_prompt_transition(
                                project_key=target.project_key,
                                before=item,
                                after=retired,
                            )
                if park_reasons:
                    park_agent_publications(target.project_key, park_reasons)
            referenced_by_diagnostics: tuple[str, ...] = ()
            if outcome.ok and outcome.skip_reason is None:
                referenced_by_diagnostics = drain_referenced_by_requests(
                    target,
                    git_runner=git_runner,
                )
            publication_diagnostics = (
                *retry_diagnostics,
                *drop_diagnostics,
                *publication_quarantine_diagnostics(target.project_key),
                *referenced_by_diagnostics,
                *referenced_by_quarantine_diagnostics(target.project_key),
            )
            if publication_diagnostics:
                outcome = replace(
                    outcome,
                    diagnostics=(
                        *outcome.diagnostics,
                        *publication_diagnostics,
                    ),
                )
            outcomes.append(outcome)
        except Exception as exc:  # noqa: BLE001 - per-project isolation contract
            outcomes.append(
                SyncOutcome(
                    target.project_key,
                    target.project,
                    error=f"agents sync failed: {exc}",
                )
            )

    result = tuple(sorted(outcomes, key=lambda item: item.project_key))
    try:
        from sase.agents_sync.status import rewrite_agents_sync_status_after_sync

        rewrite_agents_sync_status_after_sync(projects)
    except Exception:
        # A cache write must never turn an already-complete sync into failure.
        pass
    return result


def _sync_bounded_publication_retries(
    projects: Sequence[str],
    *,
    retry_limit: int,
    retry_error_classes: Sequence[str],
    retry_quarantined: bool,
    retry_retired: bool,
    retry_key: tuple[str, str] | None = None,
) -> tuple[SyncOutcome, ...]:
    """Select, revive, and publish one exact bounded request set."""

    if retry_limit < 1:
        raise ValueError("retry_limit must be positive")
    if not (retry_quarantined or retry_retired):
        raise ValueError("bounded retries require a retry lifecycle flag")
    if retry_key is not None and retry_limit != 1:
        raise ValueError("retry_key requires retry_limit=1")

    target_selection = resolve_sync_targets(projects)
    if len(target_selection.targets) != 1:
        return tuple(
            sorted(target_selection.outcomes, key=lambda item: item.project_key)
        )
    target = target_selection.targets[0]
    try:
        require_agent_owner_identity()
    except (RuntimeError, ValueError) as exc:
        return (
            SyncOutcome(
                target.project_key,
                target.project,
                error=f"owner identity is not configured: {exc}",
            ),
        )

    from sase.agents_sync.commit_publication import (
        drain_selected_agent_publications,
    )
    from sase.agents_sync.publication_outbox import (
        list_agent_publications,
        select_and_revive_agent_publications,
    )

    try:
        batch = select_and_revive_agent_publications(
            target.project_key,
            limit=retry_limit,
            retry_retired=retry_retired,
            retry_quarantined=retry_quarantined,
            error_classes=retry_error_classes,
            exact_key=retry_key,
        )
    except Exception as exc:  # noqa: BLE001 - fail before touching the sidecar.
        return (
            SyncOutcome(
                target.project_key,
                target.project,
                error=f"bounded publication selection failed: {exc}",
            ),
        )

    selected_keys = batch.logical_keys
    try:
        drain = (
            drain_selected_agent_publications(
                target.project_key,
                selected_keys,
            )
            if selected_keys
            else None
        )
        remaining = list_agent_publications(target.project_key)
    except Exception as exc:  # noqa: BLE001 - one-project failure isolation.
        return (
            SyncOutcome(
                target.project_key,
                target.project,
                error=f"bounded publication drain failed: {exc}",
                diagnostics=batch.diagnostics,
            ),
        )
    selected_count = len(selected_keys)
    resumed_count = len(batch.active)
    revived_count = len(batch.revived)
    completed_count = drain.drained if drain is not None else 0
    formatted_key = None if retry_key is None else f"{retry_key[0]}@{retry_key[1]}"
    if not selected_count:
        selection_line = (
            f"bounded retry no-op: no matching publication request {formatted_key}"
            if formatted_key is not None
            else "bounded retry no-op: no eligible publication requests"
        )
    elif formatted_key is not None:
        selection_line = (
            "bounded retry selection: "
            f"selected={selected_count} resumed={resumed_count} "
            f"revived={revived_count} key={formatted_key}"
        )
    else:
        selection_line = (
            "bounded retry selection: "
            f"selected={selected_count} resumed={resumed_count} "
            f"revived={revived_count}"
        )
    diagnostics = (
        *batch.diagnostics,
        selection_line,
        "bounded retry result: "
        f"selected={selected_count} resumed={resumed_count} "
        f"revived={revived_count} completed={completed_count} "
        f"remaining={len(remaining)}",
    )
    outcome = SyncOutcome(
        target.project_key,
        target.project,
        skip_reason=drain.skip_reason if drain is not None else None,
        error=drain.error if drain is not None else None,
        diagnostics=diagnostics,
    )
    try:
        from sase.agents_sync.status import rewrite_agents_sync_status_after_sync

        rewrite_agents_sync_status_after_sync((target.project_key,))
    except Exception:
        pass
    return (outcome,)


def _dropped_publication_diagnostics(
    dropped: Sequence[Any],
) -> tuple[str, ...]:
    """Render one line per dropped retired request, plus a count summary."""

    if not dropped:
        return ()
    plural = "" if len(dropped) == 1 else "s"
    return (
        f"dropped {len(dropped)} retired publication request{plural}",
        *(
            f"dropped retired publication request {item.global_agent}@"
            f"{item.primary_revision[:12]}: "
            f"{item.terminal_reason or item.last_error or 'unknown reason'}"
            for item in dropped
        ),
    )


def _dropped_referenced_by_diagnostics(
    dropped: Sequence[Any],
) -> tuple[str, ...]:
    """Render one line per dropped retired referenced-by request."""

    if not dropped:
        return ()
    plural = "" if len(dropped) == 1 else "s"
    return (
        f"dropped {len(dropped)} retired referenced-by request{plural}",
        *(
            f"dropped retired referenced-by request {item.global_agent}@"
            f"{item.primary_revision[:12]} -> {item.sidecar_role}:"
            f"{item.repo_relpath}: "
            f"{item.terminal_reason or item.last_error or 'unknown reason'}"
            for item in dropped
        ),
    )


@dataclass(slots=True)
class _DeferredPromptWork:
    """Queued requests whose prompt archives this sync still owes.

    ``failures`` is filled in by the export pass so the caller can keep a
    request queued instead of acknowledging a publication whose prompt never
    reached the sidecar.
    """

    requests: tuple[Any, ...] = ()
    failures: dict[tuple[str, str], DeferredPromptRestoreFailure] = field(
        default_factory=dict
    )


def _sync_project(
    target: ProjectTarget,
    owner: AgentOwnerIdentity | str,
    *,
    git_runner: GitRunner = run_git,
    lock_timeout_seconds: float = DEFAULT_SYNC_LOCK_TIMEOUT_SECONDS,
    deferred_prompts: _DeferredPromptWork | None = None,
) -> SyncOutcome:
    """Run one project's bounded mutation transaction."""

    resolved_owner = _coerce_owner(owner)

    if not target.primary_checkout.is_dir():
        return _error(target, "primary checkout does not exist")
    clone_error = ensure_agents_clone(
        target,
        git_runner=git_runner,
        lock_timeout_seconds=lock_timeout_seconds,
    )
    if clone_error is not None:
        if clone_error == "agents sync clone lock is busy":
            return _skip(target, clone_error)
        return _error(target, clone_error)

    lock_path = (
        agents_git_dir(target.sidecar_path, git_runner) / "sase-agents-sync.lock"
    )
    with bounded_agents_lock(lock_path, lock_timeout_seconds) as acquired:
        if not acquired:
            return _skip(target, "agents sync lock is busy")
        return _sync_project_locked(
            target,
            resolved_owner,
            git_runner,
            deferred_prompts,
        )


def _sync_project_locked(
    target: ProjectTarget,
    owner: AgentOwnerIdentity,
    git_runner: GitRunner,
    deferred_prompts: _DeferredPromptWork | None = None,
) -> SyncOutcome:
    def integrate_export_pass(
        pass_target: ProjectTarget,
        repo: Path,
        pass_owner: AgentOwnerIdentity,
        pass_git_runner: GitRunner,
    ) -> ExportCounts:
        return _integrate_export_pass(
            pass_target,
            repo,
            pass_owner,
            pass_git_runner,
            deferred_prompts=deferred_prompts,
        )

    return sync_project_locked(
        target,
        owner,
        git_runner,
        integrate_export_pass,
    )


def _integrate_export_pass(
    target: ProjectTarget,
    repo: Path,
    owner: AgentOwnerIdentity,
    git_runner: GitRunner,
    *,
    deferred_prompts: _DeferredPromptWork | None = None,
) -> ExportCounts:
    identity = AgentIdentitySnapshot(owner)
    # Keep one registry snapshot alive across inventory and publication.
    with name_registry_load_session():
        inventory = build_project_hood_inventory(
            target,
            identity,
            git_runner=git_runner,
        )
        published = reconcile_agent_hoods(
            target,
            repo,
            identity=identity,
            inventory=inventory,
            git_runner=git_runner,
            requested_hoods=(
                tuple(
                    item.local_hood
                    for item in deferred_prompts.requests
                    if item.scope == PUBLICATION_SCOPE_LINKED
                )
                if deferred_prompts is not None
                else ()
            ),
        )
    # A queued publication request also owns any prompt archive that was
    # deferred when the primary commit landed. This sync acknowledges the
    # request once the hood materializes, so the prompt has to be regenerated
    # here or it would be dropped with the request.
    prompt_failures = restore_deferred_prompt_archives(
        target,
        deferred_prompts.requests if deferred_prompts is not None else (),
        git_runner,
        identity=identity,
        inventory=inventory,
    )
    if deferred_prompts is not None:
        # A retry pass rebuilds the same archives, so the caller sees only the
        # failures the final pass left behind.
        deferred_prompts.failures.clear()
        deferred_prompts.failures.update(prompt_failures)
    return ExportCounts(
        diagnostics=tuple(
            dict.fromkeys(
                (
                    *published.diagnostics,
                    *(
                        failure.message
                        for failure in prompt_failures.values()
                        if not failure.pending
                    ),
                )
            )
        ),
        hoods_published=published.hoods_published,
        hoods_refreshed=published.hoods_refreshed,
        hoods_unchanged=published.hoods_unchanged,
        agent_sessions_published=published.agent_sessions_published,
        runs_published=published.runs_published,
        withheld_runs=published.withheld_runs,
        withheld_hoods=published.withheld_hoods,
    )


def _error(target: ProjectTarget, error: str, **kwargs: Any) -> SyncOutcome:
    return SyncOutcome(target.project_key, target.project, error=error, **kwargs)


def _skip(target: ProjectTarget, reason: str) -> SyncOutcome:
    return SyncOutcome(target.project_key, target.project, skip_reason=reason)


__all__ = [
    "DEFAULT_SYNC_LOCK_TIMEOUT_SECONDS",
    "abort_agents_rebase",
    "agents_ahead_count",
    "agents_git_dir",
    "agents_git_error",
    "bounded_agents_lock",
    "clean_agents_payload_worktree",
    "clean_publication_worktree",
    "commit_agents_payload_if_dirty",
    "configured_agents_lock_timeout",
    "ensure_agents_clone",
    "is_agents_non_fast_forward",
    "pull_agents_rebase",
    "sync_agents",
]
