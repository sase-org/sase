"""Local Git persistence for bead stores."""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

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


if TYPE_CHECKING:
    from sase.workspace_provider.ownership import OperationContext


class BeadWorkLaunchCommitError(RuntimeError):
    """Raised when a bead-work launch checkpoint commit fails."""


@contextmanager
def bead_store_write_lock(beads_dir: Path) -> Iterator[bool]:
    """Hold the owning repository lock across bead materialization and git.

    The yielded boolean is true when a Git-backed store lock is active. Local
    non-Git stores still execute their mutation but have no integration writer
    to serialize with.
    """
    from sase.sdd._git_contention import store_git_write_lock
    from sase.sdd._repository_transaction import (
        SddRepositoryHealthError,
        require_sdd_repository_health,
    )

    if not beads_dir.exists():
        yield False
        return
    repo_root = find_git_root(beads_dir)
    if repo_root is None:
        yield False
        return
    with store_git_write_lock(
        repo_root,
        op="bead.store_mutation",
        mutates_worktree=True,
    ) as acquired:
        if not acquired:
            raise SddRepositoryHealthError(
                f"SDD repository {repo_root} could not acquire its store write "
                "lock; no bead files were changed"
            )
        require_sdd_repository_health(repo_root)
        yield True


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


def commit_bead_claim(
    beads_dir: Path,
    bead_id: str,
    agent_name: str,
    *,
    already_locked: bool = False,
    mutation_origin: str = "user",
    operation_context: OperationContext | None = None,
) -> bool:
    """Commit a waiting claim locally for post-lock lifecycle publication."""
    return _commit_bead_state(
        beads_dir,
        message=f"chore(beads): claim {bead_id} for {agent_name}",
        auto_commit_type="beads",
        op_prefix="bead.claim",
        already_locked=already_locked,
        mutation_origin=mutation_origin,
        operation_context=operation_context,
    )


def commit_bead_claim_release(
    beads_dir: Path,
    bead_id: str,
    agent_name: str,
    *,
    already_locked: bool = False,
    mutation_origin: str = "user",
    operation_context: OperationContext | None = None,
) -> bool:
    """Commit a waiting-claim release for post-lock lifecycle publication."""
    return _commit_bead_state(
        beads_dir,
        message=f"chore(beads): release claim on {bead_id} from {agent_name}",
        auto_commit_type="beads",
        op_prefix="bead.claim_release",
        already_locked=already_locked,
        mutation_origin=mutation_origin,
        operation_context=operation_context,
    )


def commit_bead_claim_reconciliation(
    beads_dir: Path,
    *,
    already_locked: bool = False,
    mutation_origin: str = "user",
    operation_context: OperationContext | None = None,
) -> bool:
    """Commit every claim transition from one reconciliation pass."""
    return _commit_bead_state(
        beads_dir,
        message="chore(beads): reconcile bead claims",
        auto_commit_type="beads",
        op_prefix="bead.claim_reconcile",
        already_locked=already_locked,
        mutation_origin=mutation_origin,
        operation_context=operation_context,
    )


def commit_external_issue_mirror(
    beads_dir: Path,
    project: str,
    *,
    already_locked: bool = False,
    mutation_origin: str = "user",
    operation_context: OperationContext | None = None,
) -> bool:
    """Commit every bead created, noted, closed, or reopened by one issue mirror pass."""
    return _commit_bead_state(
        beads_dir,
        message=f"chore(beads): mirror external issues for {project}",
        auto_commit_type="beads",
        op_prefix="bead.external_issue_mirror",
        already_locked=already_locked,
        mutation_origin=mutation_origin,
        operation_context=operation_context,
    )


def commit_epic_graph_checkpoint(
    beads_dir: Path,
    epic_id: str,
    *,
    already_locked: bool = False,
) -> bool:
    """Commit the complete epic graph before any worker can be spawned.

    Returns False for benign no-op cases: no git repo, no bead state, or no
    staged bead-state change after adding the store.  Callers that require
    detached workers to observe the checkpoint must separately publish the
    resulting revision.
    """
    return _commit_bead_state(
        beads_dir,
        message=f"chore(beads): checkpoint approved epic graph {epic_id}",
        auto_commit_type="beads",
        op_prefix="bead.graph_checkpoint",
        already_locked=already_locked,
    )


def commit_task_work_launch(
    beads_dir: Path,
    task_id: str,
    *,
    already_locked: bool = False,
) -> bool:
    """Commit a task bead's in-progress assignment before its worker spawns."""
    return _commit_bead_state(
        beads_dir,
        message=f"chore(beads): checkpoint task work launch {task_id}",
        auto_commit_type="beads",
        op_prefix="bead.task_work_launch",
        already_locked=already_locked,
    )


def commit_failed_work_launch_recovery(
    beads_dir: Path,
    epic_id: str,
    *,
    already_locked: bool = False,
) -> bool:
    """Commit restored state after an epic launcher spawned no agents."""
    return _commit_bead_state(
        beads_dir,
        message=f"chore(beads): recover failed work launch {epic_id}",
        auto_commit_type="beads",
        op_prefix="bead.work_launch_recovery",
        already_locked=already_locked,
    )


def commit_epic_creation_rollback(
    beads_dir: Path,
    epic_id: str,
    *,
    already_locked: bool = False,
) -> bool:
    """Commit removal of an unlaunched deterministic epic graph."""
    return _commit_bead_state(
        beads_dir,
        message=f"chore(beads): rollback deterministic epic creation {epic_id}",
        auto_commit_type="beads",
        op_prefix="bead.graph_rollback",
        already_locked=already_locked,
    )


def _commit_bead_state(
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
        worktree_files, staged_files = _bead_state_change_sets(beads_dir, repo_root)
        commit_files = _union_preserving_order(worktree_files, staged_files)
        if gitignore_updated and ".gitignore" not in commit_files:
            # The rule lives outside a directory-scoped commit's paths.
            commit_files.append(".gitignore")
        if not commit_files:
            return False
        from sase.bead._stream_integrity import prepare_event_streams_for_commit

        prepared = prepare_event_streams_for_commit(repo_root, commit_files)
        seeded = _seed_bead_pages(beads_dir, repo_root, commit_files)
        if prepared.restored_paths or seeded:
            worktree_files, staged_files = _bead_state_change_sets(beads_dir, repo_root)
            commit_files = _union_preserving_order(worktree_files, staged_files)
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


def commit_recovery_records(
    beads_dir: Path,
    *,
    message: str,
    already_locked: bool = False,
    mutation_origin: str = "machine",
    operation_context: OperationContext | None = None,
) -> bool:
    """Commit recovery activation or claim files for post-lock publication."""
    return _commit_bead_state(
        beads_dir,
        message=message,
        auto_commit_type="beads",
        op_prefix="bead.recovery",
        already_locked=already_locked,
        mutation_origin=mutation_origin,
        operation_context=operation_context,
    )


def commit_failed_close_recovery(
    beads_dir: Path,
    run_id: str,
    *,
    already_locked: bool = False,
    mutation_origin: str = "user",
    operation_context: OperationContext | None = None,
) -> bool:
    """Commit a failed-close recovery for local post-lock lifecycle publication."""
    return _commit_bead_state(
        beads_dir,
        message=f"chore(beads): recover failed-run closes for {run_id}",
        auto_commit_type="beads",
        op_prefix="bead.failed_close_recovery",
        already_locked=already_locked,
        mutation_origin=mutation_origin,
        operation_context=operation_context,
    )


def commit_commit_expectation_note(
    beads_dir: Path,
    bead_id: str,
    *,
    already_locked: bool = False,
    mutation_origin: str = "user",
    operation_context: OperationContext | None = None,
) -> bool:
    """Commit a host-written ``NO COMMIT`` note for post-lock publication."""
    return _commit_bead_state(
        beads_dir,
        message=f"chore(beads): note no-commit outcome on {bead_id}",
        auto_commit_type="beads",
        op_prefix="bead.commit_expectation_note",
        already_locked=already_locked,
        mutation_origin=mutation_origin,
        operation_context=operation_context,
    )


def bead_state_is_clean(beads_dir: Path) -> bool:
    """Return whether the bead store has no tracked or untracked git changes."""
    if not beads_dir.exists():
        return True
    repo_root = find_git_root(beads_dir)
    if repo_root is None:
        return True
    try:
        files = _list_bead_state_changes(beads_dir, repo_root)
    except BeadWorkLaunchCommitError:
        return False
    return not files


def find_git_root(path: Path) -> Path | None:
    """Find the git root directory from a given path."""
    from sase.sdd._git import run_sdd_git

    result = run_sdd_git(
        ["rev-parse", "--show-toplevel"],
        cwd=path if path.is_dir() else path.parent,
        capture_output=True,
        text=True,
        check=False,
        op="bead.find_git_root",
    )
    if result.returncode == 0:
        return Path(result.stdout.strip())
    return None


def bead_store_head_sha(beads_dir: Path) -> str | None:
    """Return the beads-repo ``HEAD`` SHA, or ``None`` when unavailable."""
    from sase.sdd._git import run_sdd_git

    repo_root = find_git_root(beads_dir)
    if repo_root is None:
        return None
    result = run_sdd_git(
        ["rev-parse", "HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
        op="bead.store_head_sha",
    )
    if result.returncode != 0:
        return None
    sha = result.stdout.strip()
    return sha or None


def relative_pathspec(path: Path, repo_root: Path) -> str:
    return path.resolve().relative_to(repo_root.resolve()).as_posix()


def _bead_state_change_sets(
    beads_dir: Path, repo_root: Path
) -> tuple[list[str], list[str]]:
    """Return ``(worktree, staged)`` bead-state changes.

    The worktree list holds paths ``git add`` can match; the staged list
    holds already-staged paths (including staged deletions absent from both
    the worktree and the index) that must flow straight to the commit.
    Both lists exclude ``beads.db*`` and share the unborn-``HEAD`` fallback.
    """
    from sase.sdd._git import run_sdd_git

    rel_beads = relative_pathspec(beads_dir, repo_root)
    worktree_result = run_sdd_git(
        [
            "ls-files",
            "--modified",
            "--others",
            "--deleted",
            "--exclude-standard",
            "-z",
            "--",
            f"{rel_beads}/",
        ],
        cwd=repo_root,
        capture_output=True,
        check=False,
        op="bead.changed_files",
    )
    if worktree_result.returncode != 0:
        detail = worktree_result.stderr.decode(errors="replace").strip()
        action = f"enumerate bead-state changes under {rel_beads}"
        if detail:
            message = f"git {action} failed: {detail}"
        else:
            message = f"git {action} failed with exit code {worktree_result.returncode}"
        raise BeadWorkLaunchCommitError(message)

    staged_result = run_sdd_git(
        [
            "diff",
            "--cached",
            "--name-only",
            "-z",
            "--",
            f"{rel_beads}/",
        ],
        cwd=repo_root,
        capture_output=True,
        check=False,
        op="bead.changed_files.staged",
    )
    if staged_result.returncode == 0:
        staged_entries = staged_result.stdout.split(b"\x00")
    elif _has_head_commit(repo_root):
        detail = staged_result.stderr.decode(errors="replace").strip()
        action = f"enumerate staged bead-state changes under {rel_beads}"
        if detail:
            message = f"git {action} failed: {detail}"
        else:
            message = f"git {action} failed with exit code {staged_result.returncode}"
        raise BeadWorkLaunchCommitError(message)
    else:
        # Unborn HEAD (fresh clone, no commit yet): there is nothing to diff
        # against, so fall back to the worktree-only result instead of
        # raising.
        staged_entries = []

    db_prefix = f"{rel_beads}/beads.db"

    def _filter(entries: list[bytes]) -> list[str]:
        filtered: list[str] = []
        for entry in entries:
            if not entry:
                continue
            path = entry.decode()
            # Belt-and-suspenders: drop SQLite store paths even if .gitignore
            # is not configured (e.g. in some test setups). Production
            # always gitignores these, so this matches old pathspec-exclude
            # semantics.
            tail = path[len(db_prefix) :] if path.startswith(db_prefix) else None
            if tail is not None and (tail == "" or tail.startswith("-")):
                continue
            if path not in filtered:
                filtered.append(path)
        return filtered

    return (
        _filter(list(worktree_result.stdout.split(b"\x00"))),
        _filter(list(staged_entries)),
    )


def _list_bead_state_changes(beads_dir: Path, repo_root: Path) -> list[str]:
    """Return the bead-state files (relative to ``repo_root``) with
    uncommitted changes — modified, untracked, deleted, or staged-but-not-
    committed — excluding any files matched by ``.gitignore`` (so
    ``beads.db`` and its SQLite sidecars are never returned).
    """
    worktree_files, staged_files = _bead_state_change_sets(beads_dir, repo_root)
    return _union_preserving_order(worktree_files, staged_files)


def _union_preserving_order(first: list[str], second: list[str]) -> list[str]:
    """Return the order-preserving union of two file lists."""
    seen: dict[str, None] = {}
    for path in (*first, *second):
        if path:
            seen.setdefault(path, None)
    return list(seen)


def _has_head_commit(repo_root: Path) -> bool:
    """Return whether ``repo_root`` has at least one commit on ``HEAD``.

    A fresh clone with staged-but-uncommitted bead state has no ``HEAD`` to
    diff against, so callers use this to skip the staged-changes probe rather
    than treat an unborn branch as a failure.
    """
    from sase.sdd._git import run_sdd_git

    result = run_sdd_git(
        ["rev-parse", "--verify", "-q", "HEAD"],
        cwd=repo_root,
        capture_output=True,
        check=False,
        op="bead.has_head_commit",
    )
    return result.returncode == 0


def _bead_state_change_sets_silent(
    beads_dir: Path, repo_root: Path
) -> tuple[list[str], list[str]]:
    """Best-effort variant of :func:`_bead_state_change_sets`.

    Returns ``([], [])`` on failure so ``git_sync`` keeps its
    fire-and-forget contract while still splitting worktree from staged
    entries on success.
    """
    try:
        return _bead_state_change_sets(beads_dir, repo_root)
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
