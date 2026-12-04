"""Public API for SDD repository health and transactional integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
import logging
from pathlib import Path

from sase.sdd._repository_health import (
    SddRepositoryHealthError,
    default_git_runner,
    format_git_error,
    inspect_sdd_repository,
    require_sdd_repository_health as _require_sdd_repository_health,
    safe_git_error_text,
    sdd_rollback_mismatch,
    sdd_rollback_observation_delta,
    sdd_state_blockers,
)
from sase.sdd._repository_integration import (
    integrate_sdd_repository_transaction as _integrate_sdd_repository_transaction,
)
from sase.sdd._repository_types import (
    EventLogger,
    GitRunner,
    LockFactory,
    SddIntegrationOutcome,
    SddIntegrationStatus,
    SddRepositoryState,
)

_logger = logging.getLogger(__name__)


def require_sdd_repository_health(
    repo_root: Path,
    *,
    expected_branch: str | None = None,
) -> SddRepositoryState:
    """Fail closed unless *repo_root* is attached and free of Git operations."""
    return _require_sdd_repository_health(
        repo_root,
        expected_branch=expected_branch,
        runner=default_git_runner,
    )


def integrate_sdd_repository(
    repo_root: Path,
    *,
    beads_dir: Path | None = None,
    upstream: str = "@{upstream}",
    fetch: bool = True,
    fetch_remote: str = "origin",
    expected_branch: str | None = None,
    op_prefix: str = "sdd.integrate",
    git_runner: GitRunner | None = None,
    lock_factory: LockFactory | None = None,
    event_logger: EventLogger | None = None,
) -> SddIntegrationOutcome:
    """Fetch and rebase an SDD checkout, restoring it on every failed rebase.

    Successful integrations with an upstream update the shared freshness marker.
    """
    outcome = integrate_sdd_repository_transaction(
        repo_root,
        beads_dir=beads_dir,
        upstream=upstream,
        fetch=fetch,
        fetch_remote=fetch_remote,
        expected_branch=expected_branch,
        op_prefix=op_prefix,
        git_runner=git_runner,
        lock_factory=lock_factory,
        event_logger=event_logger,
    )
    if outcome.succeeded and outcome.upstream_present:
        from sase.sdd._integration_marker import mark_bead_integration

        try:
            mark_bead_integration(repo_root.expanduser().resolve())
        except OSError:
            # The marker is a freshness optimization. Its failure must not turn a
            # completed fetch/rebase into an integration failure.
            pass
    return outcome


def integrate_machine_managed_sdd_repository(
    repo_root: Path,
    *,
    beads_dir: Path | None = None,
    upstream: str = "@{upstream}",
    fetch: bool = True,
    fetch_remote: str = "origin",
    expected_branch: str | None = None,
    op_prefix: str = "sdd.integrate",
    git_runner: GitRunner | None = None,
    lock_factory: LockFactory | None = None,
    event_logger: EventLogger | None = None,
    clock: Callable[[], float] | None = None,
    recovery_cooldown_seconds: float | None = None,
    require_upstream_alignment: bool = False,
) -> SddIntegrationOutcome:
    """Integrate a machine-owned checkout and recover a wedged clone once.

    The ordinary integration API remains fail-closed and non-destructive. Only
    callers that own disposable workspace sidecar checkouts should use this
    operation: it snapshots local state, resets to the configured upstream, and
    retains the snapshot for manual inspection.
    """
    outcome = integrate_sdd_repository(
        repo_root,
        beads_dir=beads_dir,
        upstream=upstream,
        fetch=fetch,
        fetch_remote=fetch_remote,
        expected_branch=expected_branch,
        op_prefix=op_prefix,
        git_runner=git_runner,
        lock_factory=lock_factory,
        event_logger=event_logger,
    )
    if outcome.succeeded and require_upstream_alignment:
        alignment_error, upstream_present, alignment_timed_out = (
            _machine_upstream_alignment_error(
                repo_root,
                upstream=upstream,
                git_runner=git_runner,
                op_prefix=op_prefix,
            )
        )
        if alignment_timed_out:
            outcome = SddIntegrationOutcome(
                SddIntegrationStatus.TIMED_OUT,
                upstream_present=upstream_present,
                error=alignment_error,
            )
        elif alignment_error is not None:
            outcome = SddIntegrationOutcome(
                SddIntegrationStatus.LOCAL_CHANGES,
                upstream_present=upstream_present,
                error=alignment_error,
            )
    if outcome.succeeded or outcome.status in {
        SddIntegrationStatus.REMOTE_UNAVAILABLE,
        SddIntegrationStatus.ABORTED_UNSUPPORTED_CONFLICTS,
        # Another cooperating writer holds the lock; destructive recovery would
        # race it rather than repair anything.
        SddIntegrationStatus.LOCK_UNAVAILABLE,
        SddIntegrationStatus.TIMED_OUT,
    }:
        if outcome.succeeded:
            _safe_reap_recovery_residue(
                repo_root,
                clock=clock,
                git_runner=git_runner,
                lock_factory=lock_factory,
            )
        return outcome

    from sase.sdd._repository_recovery import (
        recover_machine_managed_sdd_repository,
    )

    recovered = recover_machine_managed_sdd_repository(
        repo_root,
        original=outcome,
        beads_dir=beads_dir,
        expected_branch=expected_branch,
        op_prefix=op_prefix,
        git_runner=git_runner,
        lock_factory=lock_factory,
        clock=clock,
        recovery_cooldown_seconds=recovery_cooldown_seconds,
        event_logger=event_logger,
    )
    if recovered.status is SddIntegrationStatus.REATTACHED:
        reattached_branch = recovered.reattached_branch
        retried = integrate_sdd_repository(
            repo_root,
            beads_dir=beads_dir,
            upstream=upstream,
            fetch=fetch,
            fetch_remote=fetch_remote,
            expected_branch=expected_branch,
            op_prefix=f"{op_prefix}.reattach_retry",
            git_runner=git_runner,
            lock_factory=lock_factory,
            event_logger=event_logger,
        )
        if retried.succeeded and require_upstream_alignment:
            alignment_error, upstream_present, alignment_timed_out = (
                _machine_upstream_alignment_error(
                    repo_root,
                    upstream=upstream,
                    git_runner=git_runner,
                    op_prefix=f"{op_prefix}.reattach_retry",
                )
            )
            if alignment_timed_out:
                retried = SddIntegrationOutcome(
                    SddIntegrationStatus.TIMED_OUT,
                    upstream_present=upstream_present,
                    error=alignment_error,
                )
            elif alignment_error is not None:
                retried = SddIntegrationOutcome(
                    SddIntegrationStatus.LOCAL_CHANGES,
                    upstream_present=upstream_present,
                    error=alignment_error,
                )
        if retried.succeeded or retried.status in {
            SddIntegrationStatus.REMOTE_UNAVAILABLE,
            SddIntegrationStatus.ABORTED_UNSUPPORTED_CONFLICTS,
            SddIntegrationStatus.LOCK_UNAVAILABLE,
            SddIntegrationStatus.TIMED_OUT,
        }:
            recovered = replace(retried, reattached_branch=reattached_branch)
        else:
            recovered = recover_machine_managed_sdd_repository(
                repo_root,
                original=retried,
                beads_dir=beads_dir,
                expected_branch=expected_branch,
                op_prefix=op_prefix,
                git_runner=git_runner,
                lock_factory=lock_factory,
                clock=clock,
                recovery_cooldown_seconds=recovery_cooldown_seconds,
                event_logger=event_logger,
            )
            recovered = replace(recovered, reattached_branch=reattached_branch)
    if recovered.succeeded and recovered.upstream_present:
        _safe_reap_recovery_residue(
            repo_root,
            clock=clock,
            git_runner=git_runner,
            lock_factory=lock_factory,
        )
        from sase.sdd._integration_marker import mark_bead_integration

        try:
            mark_bead_integration(repo_root.expanduser().resolve())
        except OSError:
            pass
    return recovered


def _machine_upstream_alignment_error(
    repo_root: Path,
    *,
    upstream: str,
    git_runner: GitRunner | None,
    op_prefix: str,
) -> tuple[str | None, bool, bool]:
    from sase.sdd._git import SddGitCommandTimeout
    from sase.sdd._repository_types import is_git_timeout

    root = repo_root.expanduser().resolve()
    runner = git_runner or default_git_runner
    try:
        upstream_result = runner(
            root,
            ["rev-parse", "--verify", upstream],
            op=f"{op_prefix}.alignment.upstream",
        )
    except SddGitCommandTimeout as exc:
        return f"git timed out: {exc}", False, True
    if is_git_timeout(upstream_result):
        detail = (upstream_result.stderr or upstream_result.stdout or "").strip()
        return (
            f"git timed out: {detail}" if detail else "git timed out",
            False,
            True,
        )
    if upstream_result.returncode != 0:
        return (
            f"SDD repository {root} has no tracking upstream; "
            "machine-managed recovery requires a configured upstream",
            False,
            False,
        )
    try:
        status = runner(
            root,
            ["status", "--porcelain=v1", "-z", "--untracked-files=all"],
            op=f"{op_prefix}.alignment.status",
        )
    except SddGitCommandTimeout as exc:
        return f"git timed out: {exc}", True, True
    if is_git_timeout(status):
        detail = (status.stderr or status.stdout or "").strip()
        return (
            f"git timed out: {detail}" if detail else "git timed out",
            True,
            True,
        )
    if status.returncode != 0:
        return (
            format_git_error("could not inspect SDD repository worktree", status),
            True,
            False,
        )
    if status.stdout:
        return (
            f"SDD repository {root} has uncommitted or untracked changes; "
            "machine-managed recovery will retain them before resetting to upstream",
            True,
            False,
        )
    try:
        published = runner(
            root,
            ["merge-base", "--is-ancestor", "HEAD", upstream],
            op=f"{op_prefix}.alignment.published",
        )
    except SddGitCommandTimeout as exc:
        return f"git timed out: {exc}", True, True
    if is_git_timeout(published):
        detail = (published.stderr or published.stdout or "").strip()
        return (
            f"git timed out: {detail}" if detail else "git timed out",
            True,
            True,
        )
    if published.returncode == 0:
        return None, True, False
    if published.returncode == 1:
        return (
            f"SDD repository {root} has unpublished commits; "
            "machine-managed recovery will retain them before resetting to upstream",
            True,
            False,
        )
    return (
        format_git_error("could not compare SDD repository with upstream", published),
        True,
        False,
    )


def _safe_reap_recovery_residue(
    repo_root: Path,
    *,
    clock: Callable[[], float] | None,
    git_runner: GitRunner | None,
    lock_factory: LockFactory | None,
) -> None:
    from sase.sdd._repository_recovery_reaper import (
        safe_reap_sdd_recovery_snapshots,
    )

    safe_reap_sdd_recovery_snapshots(
        repo_root,
        now=clock() if clock is not None else None,
        git_runner=git_runner,
        lock_factory=lock_factory,
        op_prefix="sdd.recovery_reap",
        logger=lambda message: _logger.debug(message),
    )


def integrate_sdd_repository_transaction(
    repo_root: Path,
    *,
    beads_dir: Path | None = None,
    upstream: str = "@{upstream}",
    fetch: bool = True,
    fetch_remote: str = "origin",
    expected_branch: str | None = None,
    op_prefix: str = "sdd.integrate",
    git_runner: GitRunner | None = None,
    lock_factory: LockFactory | None = None,
    event_logger: EventLogger | None = None,
) -> SddIntegrationOutcome:
    """Run one transactional fetch/rebase attempt."""
    return _integrate_sdd_repository_transaction(
        repo_root,
        beads_dir=beads_dir,
        upstream=upstream,
        fetch=fetch,
        fetch_remote=fetch_remote,
        expected_branch=expected_branch,
        op_prefix=op_prefix,
        git_runner=git_runner or default_git_runner,
        lock_factory=lock_factory,
        event_logger=event_logger,
    )


__all__ = [
    "SddIntegrationOutcome",
    "SddIntegrationStatus",
    "SddRepositoryHealthError",
    "integrate_machine_managed_sdd_repository",
    "integrate_sdd_repository",
    "require_sdd_repository_health",
]
