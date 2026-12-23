"""Uncommitted bead-state enumeration for bead stores."""

from __future__ import annotations

from pathlib import Path

from sase.bead._sync_git_repo import find_git_root, relative_pathspec


class BeadWorkLaunchCommitError(RuntimeError):
    """Raised when a bead-work launch checkpoint commit fails."""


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


def bead_state_change_sets(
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
    worktree_files, staged_files = bead_state_change_sets(beads_dir, repo_root)
    return union_preserving_order(worktree_files, staged_files)


def union_preserving_order(first: list[str], second: list[str]) -> list[str]:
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
