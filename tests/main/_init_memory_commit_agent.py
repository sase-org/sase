"""Foreign-dirty refusal and agent-run deferral tests for memory init."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from sase.main import _init_memory_apply
from sase.main.init_memory import project_deploy
from sase.main.init_memory.git_state import DirtyPath, PreInitGitState
from sase.main.init_memory.models import MemoryRootResult
from tests.main._init_memory_commit_helpers import (
    install_successful_git,
    prepare_project,
)
from tests.main.init_memory_handler_helpers import run_handler, short_note, write

__all__ = [
    "test_agent_memory_init_defers_project_commit",
    "test_agent_memory_init_ignores_message_flag",
    "test_agent_memory_init_non_tty_dirty_does_not_ask_for_message",
    "test_init_memory_foreign_dirty_refuses_without_commit",
    "test_init_memory_foreign_dirty_without_init_changes_is_noop",
]


def test_init_memory_foreign_dirty_refuses_without_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root, _home_root, _config_dir = prepare_project(tmp_path, monkeypatch)
    git_calls = install_successful_git(
        monkeypatch,
        project_root,
        status_stdout=b" M src/sase/foo.py\0",
    )
    before_hook = MagicMock(return_value=True)
    monkeypatch.setattr(_init_memory_apply, "run_before_commit_hook", before_hook)

    assert run_handler(no_commit=False) == 1

    assert (project_root / "AGENTS.md").exists()
    before_hook.assert_not_called()
    assert not any("add" in cmd for cmd in git_calls)
    assert not any("commit" in cmd for cmd in git_calls)


def test_init_memory_foreign_dirty_without_init_changes_is_noop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    git_run = MagicMock(return_value=MagicMock(returncode=0, stdout="", stderr=""))
    before_hook = MagicMock(return_value=True)
    monkeypatch.setattr(project_deploy.subprocess, "run", git_run)
    monkeypatch.setattr(_init_memory_apply, "run_before_commit_hook", before_hook)

    result = MemoryRootResult(
        root=project_root,
        written_paths=(),
        deleted_paths=(),
        unreferenced=(),
    )
    git_state = PreInitGitState(
        git_root=project_root,
        memory_dirty=(),
        other_dirty=(DirtyPath(path="src/sase/foo.py", status=" M"),),
    )

    assert (
        _init_memory_apply._deploy_to_project_repo(
            result,
            no_commit=False,
            git_state=git_state,
        )
        == 0
    )
    before_hook.assert_not_called()
    git_run.assert_not_called()


def test_agent_memory_init_defers_project_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project_root, _home_root, _config_dir = prepare_project(tmp_path, monkeypatch)
    git_calls = install_successful_git(monkeypatch, project_root)
    monkeypatch.setattr(_init_memory_apply, "run_before_commit_hook", lambda cwd: True)
    monkeypatch.setenv("SASE_AGENT_NAME", "sase-1wq.4")

    assert run_handler(no_commit=False) == 0

    assert (project_root / "sase" / "memory" / "sase.md").is_file()
    assert not any("commit" in cmd for cmd in git_calls)
    assert not any("push" in cmd for cmd in git_calls)
    captured = capsys.readouterr()
    assert "leaving the project repo uncommitted" in captured.out
    assert "host commit finalizer will commit the regenerated files" in captured.out


def test_agent_memory_init_ignores_message_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project_root, _home_root, _config_dir = prepare_project(tmp_path, monkeypatch)
    git_calls = install_successful_git(monkeypatch, project_root)
    monkeypatch.setattr(_init_memory_apply, "run_before_commit_hook", lambda cwd: True)
    monkeypatch.setenv("SASE_AGENT_NAME", "sase-1wq.4")

    assert run_handler(no_commit=False, message="docs(memory): fold") == 0

    assert not any("commit" in cmd for cmd in git_calls)
    captured = capsys.readouterr()
    assert "--message is ignored in an agent run" in captured.out


def test_agent_memory_init_non_tty_dirty_does_not_ask_for_message(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project_root, _home_root, _config_dir = prepare_project(tmp_path, monkeypatch)
    write(
        project_root / "sase" / "memory" / "obsidian.md",
        short_note("# Obsidian\n\nObsidian vault workflow."),
    )
    git_calls = install_successful_git(
        monkeypatch,
        project_root,
        status_stdout=b" M sase/memory/obsidian.md\0",
    )
    monkeypatch.setattr(_init_memory_apply, "run_before_commit_hook", lambda cwd: True)
    monkeypatch.setattr(_init_memory_apply, "_stdin_is_tty", lambda: False)
    monkeypatch.setenv("SASE_AGENT_NAME", "sase-1wq.4")

    assert run_handler(no_commit=False) == 0

    assert not any("commit" in cmd for cmd in git_calls)
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert "--message" not in combined or "ignored" in combined
    assert "Re-run with --message" not in combined
    assert "host commit finalizer will commit the regenerated files" in combined
