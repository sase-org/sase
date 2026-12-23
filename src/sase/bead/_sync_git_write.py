"""Locked staging and committing of bead state."""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import TYPE_CHECKING

from sase.bead._sync_git_changes import (
    BeadWorkLaunchCommitError,
    bead_state_change_sets,
    union_preserving_order,
)
from sase.bead._sync_git_repo import find_git_root, relative_pathspec

if TYPE_CHECKING:
    from sase.workspace_provider.ownership import OperationContext


_logger = logging.getLogger(__name__)


def _migrate_projection_off_track(beads_dir: Path, repo_root: Path) -> bool:
    """Run the projection-off untracking migration, failing open.

    The migration is idempotent and retries on the next mutation, so a
    git failure here must not block staging the mutation's own events.
    The worktree deletion flows through the caller's normal add of
    enumerated changes. Returns whether the repo ``.gitignore`` was
    amended, so a directory-scoped commit can include the rule.
    """

    try:
        from sase.bead._projection_migration import (
            migrate_projection_off_track,
        )
    except ImportError as exc:
        _logger.debug("projection-off migration unavailable: %s", exc)
        return False
    try:
        _, gitignore_updated = migrate_projection_off_track(beads_dir, repo_root)
        return gitignore_updated
    except Exception as exc:
        _logger.debug("projection-off migration failed open: %s", exc)
        return False


def _bead_worktree_lock_factory(
    *,
    already_locked: bool,
    op: str,
) -> Callable[[Path], AbstractContextManager[bool]]:
    """Pick the store-lock acquisition for one bead worktree mutation.

    Every bead writer materializes JSONL into a shared SDD worktree and then
    commits it, so none of them may proceed unlocked. They wait on the
    worktree-mutation bound and fail closed, or hand off a lock the caller
    already owns.
    """
    from sase.sdd._git_contention import (
        handoff_store_git_write_lock,
        store_git_write_lock_factory,
    )

    if already_locked:
        return handoff_store_git_write_lock
    return store_git_write_lock_factory(op=op, mutates_worktree=True)


def git_sync(beads_dir: Path, *, already_locked: bool = False) -> None:
    """Stage bead state in git (does not commit)."""
    from sase.sdd._git_contention import run_sdd_git_write
    from sase.sdd._repository_transaction import (
        SddRepositoryHealthError,
        require_sdd_repository_health,
    )

    if not beads_dir.exists():
        return
    repo_root = find_git_root(beads_dir)
    if repo_root is None:
        return
    lock_factory = _bead_worktree_lock_factory(
        already_locked=already_locked,
        op="bead.git_sync",
    )
    with lock_factory(repo_root) as acquired:
        if not acquired:
            raise SddRepositoryHealthError(
                f"SDD repository {repo_root} could not acquire its store write "
                "lock; no bead files were staged"
            )
        require_sdd_repository_health(repo_root)
        _migrate_projection_off_track(beads_dir, repo_root)
        worktree_files, _ = _bead_state_change_sets_silent(beads_dir, repo_root)
        if not worktree_files:
            return
        run_sdd_git_write(
            ["add", "--", *worktree_files],
            cwd=repo_root,
            capture_output=True,
            check=False,
            op="bead.git_sync.add",
        )


def commit_bead_state(
    beads_dir: Path,
    *,
    message: str,
    auto_commit_type: str,
    op_prefix: str,
    already_locked: bool,
    mutation_origin: str = "user",
    operation_context: OperationContext | None = None,
) -> bool:
    """Commit only changed bead-state files with a stage-specific message.

    Already-staged entries (including staged deletions whose paths match
    nothing on disk) are committed without being passed to ``git add``;
    only worktree changes are added.
    """
    from sase.sdd._git import run_sdd_git
    from sase.sdd._repository_transaction import (
        SddRepositoryHealthError,
        require_sdd_repository_health,
    )
    from sase.workspace_provider.ownership import authorize_store_mutation

    if not beads_dir.exists():
        return False
    repo_root = find_git_root(beads_dir)
    if repo_root is None:
        return False
    authorize_store_mutation(
        repo_root,
        mutation_origin=mutation_origin,
        context=operation_context,
    )

    rel_beads = relative_pathspec(beads_dir, repo_root)
    lock_factory = _bead_worktree_lock_factory(
        already_locked=already_locked,
        op=op_prefix,
    )
    with lock_factory(repo_root) as acquired:
        if not acquired:
            raise SddRepositoryHealthError(
                f"SDD repository {repo_root} could not acquire its store write "
                "lock; no bead files were staged"
            )
        require_sdd_repository_health(repo_root)
        gitignore_updated = _migrate_projection_off_track(beads_dir, repo_root)
        worktree_files, staged_files = bead_state_change_sets(beads_dir, repo_root)
        commit_files = union_preserving_order(worktree_files, staged_files)
        if gitignore_updated and ".gitignore" not in commit_files:
            # The rule lives outside a directory-scoped commit's paths.
            commit_files.append(".gitignore")
        if not commit_files:
            return False
        from sase.bead._stream_integrity import prepare_event_streams_for_commit

        prepared = prepare_event_streams_for_commit(repo_root, commit_files)
        seeded = _seed_bead_pages(beads_dir, repo_root, commit_files)
        if prepared.restored_paths or seeded:
            worktree_files, staged_files = bead_state_change_sets(beads_dir, repo_root)
            commit_files = union_preserving_order(worktree_files, staged_files)
            if gitignore_updated and ".gitignore" not in commit_files:
                commit_files.append(".gitignore")
            if not commit_files:
                return False
        add_files = list(worktree_files)
        if gitignore_updated and ".gitignore" not in add_files:
            # The amended ignore rule is a worktree modification, so adding
            # it is safe even when it was not enumerated above.
            add_files.append(".gitignore")
        if add_files:
            _run_git_write_or_raise(
                ["add", "--", *add_files],
                cwd=repo_root,
                action=f"stage {rel_beads}",
                op=f"{op_prefix}.add",
            )

        diff_result = run_sdd_git(
            ["diff", "--cached", "--quiet", "--", *commit_files],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
            op=f"{op_prefix}.diff_cached",
        )
        if diff_result.returncode == 0:
            return False
        if diff_result.returncode != 1:
            raise BeadWorkLaunchCommitError(
                _format_git_failure(
                    f"inspect staged changes for {rel_beads}", diff_result
                )
            )

        from sase.workflows.commit.runtime_tags import (
            apply_auto_commit_tags_with_runtime,
        )

        message = apply_auto_commit_tags_with_runtime(message, auto_commit_type)
        _run_git_write_or_raise(
            ["commit", "-m", message, "--", *commit_files],
            cwd=repo_root,
            action=f"commit {rel_beads}",
            op=f"{op_prefix}.commit",
        )
    return True


def _seed_bead_pages(
    beads_dir: Path,
    repo_root: Path,
    commit_files: list[str],
) -> tuple[Path, ...]:
    """Seed pages for beads this commit births, inside the same commit.

    Only a store that owns its whole repository (a split beads sidecar)
    can hold pages, and then ``commit_files`` are already beads-relative.
    Seeding is best-effort and never raises.
    """
    if beads_dir.resolve() != repo_root.resolve():
        return ()
    from sase.bead_pages.seeding import seed_missing_bead_pages

    return seed_missing_bead_pages(beads_dir, changed_paths=commit_files)


def _bead_state_change_sets_silent(
    beads_dir: Path, repo_root: Path
) -> tuple[list[str], list[str]]:
    """Best-effort variant of :func:`bead_state_change_sets`.

    Returns ``([], [])`` on failure so ``git_sync`` keeps its
    fire-and-forget contract while still splitting worktree from staged
    entries on success.
    """
    try:
        return bead_state_change_sets(beads_dir, repo_root)
    except BeadWorkLaunchCommitError:
        return [], []


def _run_git_write_or_raise(
    args: list[str],
    *,
    cwd: Path,
    action: str,
    op: str,
) -> None:
    from sase.sdd._git_contention import run_sdd_git_write

    result = run_sdd_git_write(
        args,
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        op=op,
    )
    if result.returncode != 0:
        raise BeadWorkLaunchCommitError(_format_git_failure(action, result))


def _format_git_failure(
    action: str,
    result: subprocess.CompletedProcess[str],
) -> str:
    detail = (result.stderr or result.stdout or "").strip()
    if detail:
        return f"git {action} failed: {detail}"
    return f"git {action} failed with exit code {result.returncode}"
