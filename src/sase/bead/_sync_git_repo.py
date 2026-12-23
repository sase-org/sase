"""Git repository lookup and store locking for bead stores."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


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
