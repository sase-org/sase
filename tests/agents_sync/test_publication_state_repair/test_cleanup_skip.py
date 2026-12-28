"""Post-repair worktree cleanup skipping on unchanged state-repair windows."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from sase.agents_sync import git_sync_ops
from sase.agents_sync.git import run_git
from sase.agents_sync.inventory_models import ProjectHoodInventory
from sase.agents_sync.models import ProjectTarget
from sase.agents_sync.publication_state_repair import repair_project_run_states
from sase.core.agent_identity_facade import AgentIdentitySnapshot
from tests.agents_sync.test_publication_state_repair._helpers import (
    OWNER,
    commit_push,
    inv_run,
    make_loader,
    setup_repair,
)


def _count_cleanups(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    real_clean = git_sync_ops.clean_agents_payload_worktree
    calls: list[Path] = []

    def counting(repo: Path, git_runner: Any, **kwargs: Any) -> str | None:
        calls.append(repo)
        return real_clean(repo, git_runner, **kwargs)

    monkeypatch.setattr(git_sync_ops, "clean_agents_payload_worktree", counting)
    return calls


def test_unchanged_window_runs_one_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _remote, sync_target = setup_repair(
        tmp_path, runs=[("foo", "foo.job", "run-1", "waiting")]
    )
    cleanups = _count_cleanups(monkeypatch)
    status_calls: list[list[str]] = []

    def recording_runner(
        cwd: Path, args: list[str], *, network: bool = False, op: str = ""
    ) -> subprocess.CompletedProcess[str]:
        if args and args[0] == "status":
            status_calls.append(list(args))
        return run_git(cwd, args, network=network, op=op)

    report = repair_project_run_states(
        sync_target,
        OWNER,
        apply=True,
        git_runner=recording_runner,
        inventory_loader=make_loader([inv_run("run-1", "foo.job", "waiting")], []),
    )

    assert report.error is None
    assert (report.changed, report.committed) == (0, False)
    assert len(cleanups) == 1
    assert len(status_calls) == 1
    assert status_calls[0][:4] == [
        "status",
        "--porcelain",
        "--ignored",
        "--untracked-files=all",
    ]


def test_unchanged_window_still_sweeps_leftover_publication_scratch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _remote, sync_target = setup_repair(
        tmp_path, runs=[("foo", "foo.job", "run-1", "waiting")]
    )
    cleanups = _count_cleanups(monkeypatch)
    stage = sync_target.sidecar_path / ".sase-v2-stage-deadbeef"
    backup = sync_target.sidecar_path / ".sase-v2-backup-deadbeef"

    def loader_creating_scratch(
        _target: ProjectTarget,
        _identity: AgentIdentitySnapshot,
        _hoods: frozenset[str],
    ) -> ProjectHoodInventory:
        stage.mkdir()
        (stage / "README.md").write_text("staged\n", encoding="utf-8")
        backup.mkdir()
        (backup / "README.md").write_text("backup\n", encoding="utf-8")
        return ProjectHoodInventory(
            OWNER, "proj", (inv_run("run-1", "foo.job", "waiting"),)
        )

    report = repair_project_run_states(
        sync_target,
        OWNER,
        apply=True,
        inventory_loader=loader_creating_scratch,
    )

    assert report.error is None
    assert (report.changed, report.committed) == (0, False)
    assert len(cleanups) == 1
    assert not stage.exists()
    assert not backup.exists()


def test_leftover_ignored_file_in_payload_runs_two_cleanups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _remote, sync_target = setup_repair(
        tmp_path, runs=[("foo", "foo.job", "run-1", "waiting")]
    )
    (sync_target.sidecar_path / ".gitignore").write_text("*.tmp\n", encoding="utf-8")
    commit_push(sync_target.sidecar_path, "add gitignore")
    cleanups = _count_cleanups(monkeypatch)
    ignored_file = sync_target.sidecar_path / "agents" / "leftover.tmp"

    def loader_creating_ignored(
        _target: ProjectTarget,
        _identity: AgentIdentitySnapshot,
        _hoods: frozenset[str],
    ) -> ProjectHoodInventory:
        ignored_file.write_text("ignored payload file\n", encoding="utf-8")
        return ProjectHoodInventory(
            OWNER, "proj", (inv_run("run-1", "foo.job", "waiting"),)
        )

    report = repair_project_run_states(
        sync_target,
        OWNER,
        apply=True,
        inventory_loader=loader_creating_ignored,
    )

    assert report.error is None
    assert (report.changed, report.committed) == (0, False)
    assert len(cleanups) == 2
    assert not ignored_file.exists()


def test_changed_window_runs_two_cleanups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _remote, sync_target = setup_repair(
        tmp_path, runs=[("foo", "foo.job", "run-1", "active")]
    )
    cleanups = _count_cleanups(monkeypatch)

    report = repair_project_run_states(
        sync_target,
        OWNER,
        apply=True,
        inventory_loader=make_loader([inv_run("run-1", "foo.job", "completed")], []),
    )

    assert report.error is None
    assert report.changed == 1 and report.committed is True
    assert len(cleanups) == 2


def test_failed_window_runs_two_cleanups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _remote, sync_target = setup_repair(
        tmp_path, runs=[("foo", "foo.job", "run-1", "active")]
    )
    cleanups = _count_cleanups(monkeypatch)

    report = repair_project_run_states(
        sync_target,
        OWNER,
        apply=True,
        inventory_loader=make_loader([inv_run("run-1", "foo.job", "completed")], []),
        work_budget_seconds=0,
    )

    assert report.error is not None
    assert len(cleanups) == 2


def test_failed_status_probe_falls_back_to_second_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _remote, sync_target = setup_repair(
        tmp_path, runs=[("foo", "foo.job", "run-1", "waiting")]
    )
    cleanups = _count_cleanups(monkeypatch)

    def failing_status_runner(
        cwd: Path, args: list[str], *, network: bool = False, op: str = ""
    ) -> subprocess.CompletedProcess[str]:
        if args and args[0] == "status":
            return subprocess.CompletedProcess(args, 128, "", "fatal: status failed")
        return run_git(cwd, args, network=network, op=op)

    report = repair_project_run_states(
        sync_target,
        OWNER,
        apply=True,
        git_runner=failing_status_runner,
        inventory_loader=make_loader([inv_run("run-1", "foo.job", "waiting")], []),
    )

    assert report.error is None
    assert len(cleanups) == 2


def test_unchanged_window_surfaces_scratch_sweep_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _remote, sync_target = setup_repair(
        tmp_path, runs=[("foo", "foo.job", "run-1", "waiting")]
    )
    cleanups = _count_cleanups(monkeypatch)
    monkeypatch.setattr(
        git_sync_ops,
        "sweep_publication_scratch",
        lambda _repo: "could not remove publication scratch: busy",
    )

    report = repair_project_run_states(
        sync_target,
        OWNER,
        apply=True,
        inventory_loader=make_loader([inv_run("run-1", "foo.job", "waiting")], []),
    )

    assert len(cleanups) == 1
    assert report.error == "could not remove publication scratch: busy"
