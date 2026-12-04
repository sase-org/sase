"""Git commit publication cooperates with SDD store write locks."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from sase.sdd._git_contention import store_git_write_lock, store_write_lock_is_held
from sase.vcs_provider._types import CommandOutput
from sase.vcs_provider.plugins.bare_git import BareGitPlugin
from tests.sdd_store._helpers import clone, commit_all, git, init_bare_repo


def _remote_clone(tmp_path: Path) -> Path:
    remote = tmp_path / "remote.git"
    seed = tmp_path / "seed"
    worker = tmp_path / "worker"
    init_bare_repo(remote)
    clone(remote, seed)
    (seed / "base.md").write_text("base\n", encoding="utf-8")
    commit_all(seed, "seed")
    git(["push", "-u", "origin", "main"], seed)
    clone(remote, worker)
    (worker / "change.md").write_text("change\n", encoding="utf-8")
    return worker


def test_commit_rebase_are_locked_but_fetch_and_push_are_not(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _remote_clone(tmp_path)
    plugin = BareGitPlugin()
    original_run = plugin._run
    lock_state: dict[str, list[bool]] = {
        "commit": [],
        "rebase": [],
        "fetch": [],
        "push": [],
    }

    def recording_run(cmd: list[str], cwd: str, **kwargs: Any) -> CommandOutput:
        if cmd[:2] == ["git", "commit"]:
            lock_state["commit"].append(store_write_lock_is_held(repo))
        elif cmd[:2] == ["git", "rebase"]:
            lock_state["rebase"].append(store_write_lock_is_held(repo))
        elif cmd[:2] == ["git", "fetch"]:
            lock_state["fetch"].append(store_write_lock_is_held(repo))
        elif cmd[:2] == ["git", "push"]:
            lock_state["push"].append(store_write_lock_is_held(repo))
            return CommandOutput(0, "", "")
        return original_run(cmd, cwd, **kwargs)

    monkeypatch.setattr(plugin, "_run", recording_run)
    ok, result = plugin.vcs_create_commit(
        {"message": "change: publish", "files": ["change.md"]},
        str(repo),
    )

    assert ok is True
    assert result is not None
    assert lock_state["commit"] == [True]
    assert lock_state["rebase"] and all(lock_state["rebase"])
    assert lock_state["fetch"] and not any(lock_state["fetch"])
    assert lock_state["push"] and not any(lock_state["push"])


def test_commit_skips_reacquisition_when_caller_holds_lock(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(["init", "-b", "main"], repo)
    git(["config", "user.email", "sase-test@example.com"], repo)
    git(["config", "user.name", "SASE Test"], repo)
    (repo / "base.md").write_text("base\n", encoding="utf-8")
    commit_all(repo, "seed")
    (repo / "change.md").write_text("change\n", encoding="utf-8")

    with store_git_write_lock(repo, op="test.outer", mutates_worktree=True) as acquired:
        assert acquired is True
        ok, result = BareGitPlugin().vcs_create_commit(
            {"message": "change: publish", "files": ["change.md"]},
            str(repo),
        )

    assert ok is True
    assert result is not None
    assert git(["log", "-1", "--format=%s"], repo).stdout.strip() == "change: publish"


def test_busy_commit_lock_refuses_to_stage_or_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(["init", "-b", "main"], repo)
    git(["config", "user.email", "sase-test@example.com"], repo)
    git(["config", "user.name", "SASE Test"], repo)
    (repo / "base.md").write_text("base\n", encoding="utf-8")
    commit_all(repo, "seed")
    (repo / "change.md").write_text("change\n", encoding="utf-8")

    @contextmanager
    def unavailable_lock(
        _root: Path,
        *,
        op: str | None = None,
        mutates_worktree: bool = False,
    ) -> Iterator[bool]:
        assert op == "vcs.commit.create"
        assert mutates_worktree is True
        yield False

    monkeypatch.setattr(
        "sase.sdd._git_contention.store_git_write_lock", unavailable_lock
    )
    ok, error = BareGitPlugin().vcs_create_commit(
        {"message": "change: publish", "files": ["change.md"]},
        str(repo),
    )

    assert ok is False
    assert error == (
        f"{repo.resolve()} store write lock is busy; "
        "retry after the active writer finishes"
    )
    assert git(["log", "-1", "--format=%s"], repo).stdout.strip() == "seed"
    assert git(["status", "--porcelain"], repo).stdout.strip() == "?? change.md"


def test_busy_rebase_lock_keeps_commit_local_and_records_unpushed_marker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sase.workflows.commit.commit_tracking as commit_tracking

    repo = _remote_clone(tmp_path)
    plugin = BareGitPlugin()
    real_lock = store_git_write_lock
    lock_ops: list[str | None] = []
    git_rebases: list[list[str]] = []
    marker_calls: list[dict[str, object]] = []

    @contextmanager
    def fail_rebase_lock(
        root: Path,
        *,
        op: str | None = None,
        mutates_worktree: bool = False,
    ) -> Iterator[bool]:
        lock_ops.append(op)
        if op == "vcs.commit.push_rebase":
            yield False
        else:
            with real_lock(
                root,
                op=op,
                mutates_worktree=mutates_worktree,
            ) as acquired:
                yield acquired

    def recording_run(cmd: list[str], cwd: str, **kwargs: Any) -> CommandOutput:
        if cmd[:2] == ["git", "rebase"]:
            git_rebases.append(cmd)
        return original_run(cmd, cwd, **kwargs)

    original_run = plugin._run

    def record_marker(*args: object, **kwargs: object) -> None:
        marker_calls.append(kwargs)

    monkeypatch.setattr(
        "sase.sdd._git_contention.store_git_write_lock", fail_rebase_lock
    )
    monkeypatch.setattr(plugin, "_run", recording_run)
    monkeypatch.setattr(commit_tracking, "write_unpushed_commit_marker", record_marker)
    ok, error = plugin.vcs_create_commit(
        {"message": "change: publish", "files": ["change.md"]},
        str(repo),
    )

    assert ok is False
    assert "created locally" in (error or "")
    assert "store write lock is busy" in (error or "")
    assert lock_ops == ["vcs.commit.create", "vcs.commit.push_rebase"]
    assert git_rebases == []
    assert git(["log", "-1", "--format=%s"], repo).stdout.strip() == "change: publish"
    assert marker_calls
    assert "store write lock is busy" in str(marker_calls[0].get("push_error"))
