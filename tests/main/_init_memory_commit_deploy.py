"""Default project-deploy commit, push, and hook tests for memory init."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from sase.main import _init_memory_apply, _init_memory_support
from sase.main.init_memory import project_deploy
from tests.main._init_memory_commit_helpers import (
    install_successful_git,
    prepare_project,
    without_project_detection,
)
from tests.main.init_memory_handler_helpers import patch_standard_paths, run_handler

__all__ = [
    "test_enable_project_memory_stages_created_local_config",
    "test_init_memory_default_commits_and_pushes_project_changes",
    "test_init_memory_failing_before_hook_aborts_project_deploy",
    "test_init_memory_no_commit_skips_project_deploy",
    "test_init_memory_no_upstream_commits_and_skips_pull_push",
]


def test_init_memory_default_commits_and_pushes_project_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root = tmp_path / "project"
    home_root = tmp_path / "home"
    config_dir = tmp_path / "config"
    project_root.mkdir()
    home_root.mkdir()
    patch_standard_paths(
        monkeypatch,
        project_root=project_root,
        home_root=home_root,
        config_dir=config_dir,
    )
    monkeypatch.setattr(
        _init_memory_support, "project_memory_name", lambda root: "project"
    )

    git_calls: list[list[str]] = []

    def fake_run(*args: Any, **kwargs: Any) -> MagicMock:
        cmd: list[str] = args[0] if args else kwargs.get("cmd", [])
        git_calls.append(cmd)
        if "rev-parse" in cmd:
            return MagicMock(returncode=0, stdout=f"{project_root}\n", stderr="")
        if "status" in cmd:
            return MagicMock(returncode=0, stdout=b"", stderr=b"")
        if "diff" in cmd and "--cached" in cmd:
            return MagicMock(returncode=1, stdout="", stderr="")
        if "commit" in cmd:
            return MagicMock(
                returncode=0,
                stdout="[main abc1234] chore: run sase init memory\n",
                stderr="",
            )
        if "pull" in cmd:
            return MagicMock(returncode=0, stdout="Already up to date.\n", stderr="")
        if "push" in cmd:
            return MagicMock(returncode=0, stdout="", stderr="To origin\n")
        return MagicMock(returncode=0, stdout="", stderr="")

    before_hook_calls: list[str] = []

    def fake_before_hook(cwd: str) -> bool:
        before_hook_calls.append(cwd)
        return True

    monkeypatch.setattr(_init_memory_apply, "run_before_commit_hook", fake_before_hook)
    monkeypatch.setattr(
        _init_memory_apply, "sync_init_repos", lambda *_args, **_kwargs: ()
    )
    monkeypatch.setattr(project_deploy.subprocess, "run", fake_run)

    assert run_handler(no_commit=False) == 0

    assert before_hook_calls == [str(project_root)]
    deploy_git_calls = without_project_detection(git_calls)
    verbs = [cmd[cmd.index("git") + 3] for cmd in deploy_git_calls if cmd[0] == "git"]
    assert verbs == [
        "rev-parse",
        "status",
        "add",
        "add",
        "add",
        "add",
        "add",
        "add",
        "add",
        "add",
        "add",
        "add",
        "add",
        "add",
        "add",
        "add",
        "add",
        "add",
        "diff",
        "commit",
        "rev-parse",
        "pull",
        "push",
    ]
    add_paths = [
        Path(cmd[-1])
        for cmd in deploy_git_calls
        if cmd[0] == "git" and cmd[cmd.index("git") + 3] == "add"
    ]
    assert (
        project_root / "sase" / "memory" / "assets" / "memory-directory-map.png"
        in add_paths
    )
    assert project_root / "sase" / "memory" / "sase_artifacts.md" in add_paths
    assert project_root / "sase" / "memory" / "sase_beads.md" in add_paths
    assert project_root / "sase" / "memory" / "sase_flags.md" not in add_paths
    assert project_root / "sase" / "memory" / "sase_sizes.md" in add_paths
    assert project_root / "sase" / "artifact_relations.json" in add_paths
    assert project_root / "sase" / "memory" / "task_types.md" in add_paths
    assert project_root / "sase" / "memory" / "task_types" / "bug.md" in add_paths
    assert project_root / "sase" / "memory" / "task_types" / "feature.md" in add_paths
    assert project_root / "sase" / "task_types.json" in add_paths
    commit_calls = [cmd for cmd in git_calls if "commit" in cmd and "-m" in cmd]
    assert commit_calls
    message = commit_calls[0][commit_calls[0].index("-m") + 1]
    assert message == "chore: run sase init memory\n\nSASE_TYPE=memory"


def test_enable_project_memory_stages_created_local_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root, _home_root, _config_dir = prepare_project(tmp_path, monkeypatch)
    (project_root / "sase.yml").unlink()
    git_calls = install_successful_git(monkeypatch, project_root)
    monkeypatch.setattr(_init_memory_apply, "run_before_commit_hook", lambda cwd: True)

    assert run_handler(no_commit=False, enable_project_memory=True) == 0

    assert any(
        "add" in cmd and Path(cmd[-1]) == project_root / "sase" / "sase.yml"
        for cmd in git_calls
    )


def test_init_memory_no_upstream_commits_and_skips_pull_push(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project_root = tmp_path / "project"
    home_root = tmp_path / "home"
    config_dir = tmp_path / "config"
    project_root.mkdir()
    home_root.mkdir()
    patch_standard_paths(
        monkeypatch,
        project_root=project_root,
        home_root=home_root,
        config_dir=config_dir,
    )
    monkeypatch.setattr(
        _init_memory_support, "project_memory_name", lambda root: "project"
    )

    git_calls: list[list[str]] = []

    def fake_run(*args: Any, **kwargs: Any) -> MagicMock:
        cmd: list[str] = args[0] if args else kwargs.get("cmd", [])
        git_calls.append(cmd)
        if "@{u}" in cmd:
            return MagicMock(returncode=128, stdout="", stderr="no upstream")
        if "rev-parse" in cmd:
            return MagicMock(returncode=0, stdout=f"{project_root}\n", stderr="")
        if "status" in cmd:
            return MagicMock(returncode=0, stdout=b"", stderr=b"")
        if "diff" in cmd and "--cached" in cmd:
            return MagicMock(returncode=1, stdout="", stderr="")
        if "commit" in cmd:
            return MagicMock(
                returncode=0,
                stdout="[main abc1234] chore: run sase init memory\n",
                stderr="",
            )
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(_init_memory_apply, "run_before_commit_hook", lambda cwd: True)
    monkeypatch.setattr(project_deploy.subprocess, "run", fake_run)

    assert run_handler(no_commit=False) == 0

    deploy_git_calls = without_project_detection(git_calls)
    assert any("commit" in cmd for cmd in deploy_git_calls)
    assert any("@{u}" in cmd for cmd in deploy_git_calls)
    assert not any("pull" in cmd for cmd in deploy_git_calls)
    assert not any("push" in cmd for cmd in deploy_git_calls)
    assert "init memory: no upstream configured; skipping pull/push" in (
        capsys.readouterr().out
    )


def test_init_memory_no_commit_skips_project_deploy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root = tmp_path / "project"
    home_root = tmp_path / "home"
    config_dir = tmp_path / "config"
    project_root.mkdir()
    home_root.mkdir()
    patch_standard_paths(
        monkeypatch,
        project_root=project_root,
        home_root=home_root,
        config_dir=config_dir,
    )
    monkeypatch.setattr(
        _init_memory_support, "project_memory_name", lambda root: "project"
    )

    before_hook = MagicMock(return_value=True)
    git_run = MagicMock(return_value=MagicMock(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(_init_memory_apply, "run_before_commit_hook", before_hook)
    monkeypatch.setattr(
        _init_memory_apply, "sync_init_repos", lambda *_args, **_kwargs: ()
    )
    monkeypatch.setattr(project_deploy.subprocess, "run", git_run)

    assert run_handler(no_commit=True) == 0
    before_hook.assert_not_called()
    assert (
        without_project_detection([call.args[0] for call in git_run.call_args_list])
        == []
    )


def test_init_memory_failing_before_hook_aborts_project_deploy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root = tmp_path / "project"
    home_root = tmp_path / "home"
    config_dir = tmp_path / "config"
    project_root.mkdir()
    home_root.mkdir()
    patch_standard_paths(
        monkeypatch,
        project_root=project_root,
        home_root=home_root,
        config_dir=config_dir,
    )
    monkeypatch.setattr(
        _init_memory_support, "project_memory_name", lambda root: "project"
    )

    git_calls: list[list[str]] = []

    def fake_run(*args: Any, **kwargs: Any) -> MagicMock:
        cmd: list[str] = args[0] if args else kwargs.get("cmd", [])
        git_calls.append(cmd)
        if "rev-parse" in cmd:
            return MagicMock(returncode=0, stdout=f"{project_root}\n", stderr="")
        if "status" in cmd:
            return MagicMock(returncode=0, stdout=b"", stderr=b"")
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(_init_memory_apply, "run_before_commit_hook", lambda cwd: False)
    monkeypatch.setattr(
        _init_memory_apply, "sync_init_repos", lambda *_args, **_kwargs: ()
    )
    monkeypatch.setattr(project_deploy.subprocess, "run", fake_run)

    assert run_handler(no_commit=False) == 1

    deploy_git_calls = without_project_detection(git_calls)
    assert [cmd[cmd.index("git") + 3] for cmd in deploy_git_calls] == [
        "rev-parse",
        "status",
    ]
