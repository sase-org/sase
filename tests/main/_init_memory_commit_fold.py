"""Folded dirty-path and commit-message tests for memory init."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from sase.amd.constants import PROJECT_PROVIDER_SHIM_FILES
from sase.main import _init_memory_apply
from tests.main._init_memory_commit_helpers import (
    install_successful_git,
    prepare_project,
)
from tests.main.init_memory_handler_helpers import run_handler, short_note, write

__all__ = [
    "test_init_memory_agents_trigger_plus_unrelated_dirty_path_refuses_all",
    "test_init_memory_dirty_agents_without_dependent_shim_change_is_noop",
    "test_init_memory_folds_memory_dirty_preserves_conventional_message",
    "test_init_memory_folds_memory_dirty_with_message",
    "test_init_memory_folds_memory_dirty_with_tty_prompt",
    "test_init_memory_folds_nested_agents_trigger_with_generated_shims",
    "test_init_memory_folds_root_agents_trigger_with_generated_shims",
    "test_init_memory_generated_agents_output_is_not_a_foldable_trigger",
    "test_init_memory_memory_dirty_empty_prompt_aborts_before_staging",
    "test_init_memory_memory_dirty_eof_prompt_aborts_before_staging",
    "test_init_memory_memory_dirty_non_tty_without_message_refuses",
]


def test_init_memory_folds_memory_dirty_with_message(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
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

    before_hook_calls: list[str] = []
    monkeypatch.setattr(
        _init_memory_apply,
        "run_before_commit_hook",
        lambda cwd: not before_hook_calls.append(cwd),
    )

    assert (
        run_handler(
            no_commit=False,
            message="document obsidian vault workflow",
        )
        == 0
    )

    assert before_hook_calls == [str(project_root)]
    assert any(
        "add" in cmd and cmd[-1].endswith("sase/memory/obsidian.md")
        for cmd in git_calls
    )
    commit_calls = [cmd for cmd in git_calls if "commit" in cmd and "-m" in cmd]
    message = commit_calls[0][commit_calls[0].index("-m") + 1]
    assert (
        message == "docs(memory): document obsidian vault workflow\n\nSASE_TYPE=memory"
    )


def test_init_memory_folds_root_agents_trigger_with_generated_shims(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root, _home_root, _config_dir = prepare_project(tmp_path, monkeypatch)
    (project_root / "sase.yml").unlink()
    write(
        project_root / "AGENTS.md", "# Project Instructions\n\nUse the project rules.\n"
    )
    git_calls = install_successful_git(
        monkeypatch,
        project_root,
        status_stdout=b" M AGENTS.md\0",
    )
    monkeypatch.setattr(_init_memory_apply, "run_before_commit_hook", lambda cwd: True)
    monkeypatch.setattr(_init_memory_apply, "_stdin_is_tty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda: "sync project instructions")

    assert run_handler(no_commit=False) == 0

    add_paths = {Path(cmd[-1]) for cmd in git_calls if cmd[0] == "git" and "add" in cmd}
    assert add_paths == {
        project_root / "AGENTS.md",
        *(project_root / filename for filename in PROJECT_PROVIDER_SHIM_FILES),
    }
    commit = next(cmd for cmd in git_calls if "commit" in cmd and "-m" in cmd)
    message = commit[commit.index("-m") + 1]
    assert message == "docs(memory): sync project instructions\n\nSASE_TYPE=memory"


def test_init_memory_folds_nested_agents_trigger_with_generated_shims(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root, _home_root, _config_dir = prepare_project(tmp_path, monkeypatch)
    assert run_handler() == 0
    nested = project_root / "demos" / "tapes"
    write(nested / "AGENTS.md", "# Tape Instructions\n\nUse vhs for tapes.\n")
    git_calls = install_successful_git(
        monkeypatch,
        project_root,
        status_stdout=b" M demos/tapes/AGENTS.md\0",
    )
    monkeypatch.setattr(_init_memory_apply, "run_before_commit_hook", lambda cwd: True)

    assert run_handler(no_commit=False, message="document tape workflow") == 0

    add_paths = {Path(cmd[-1]) for cmd in git_calls if cmd[0] == "git" and "add" in cmd}
    assert nested / "AGENTS.md" in add_paths
    assert {nested / filename for filename in PROJECT_PROVIDER_SHIM_FILES}.issubset(
        add_paths
    )


def test_init_memory_agents_trigger_plus_unrelated_dirty_path_refuses_all(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root, _home_root, _config_dir = prepare_project(tmp_path, monkeypatch)
    (project_root / "sase.yml").unlink()
    write(project_root / "AGENTS.md", "# Project Instructions\n")
    git_calls = install_successful_git(
        monkeypatch,
        project_root,
        status_stdout=b" M AGENTS.md\0 M src/sase/foo.py\0",
    )
    before_hook = MagicMock(return_value=True)
    monkeypatch.setattr(_init_memory_apply, "run_before_commit_hook", before_hook)

    assert run_handler(no_commit=False, message="sync instructions") == 1

    before_hook.assert_not_called()
    assert not any("add" in cmd for cmd in git_calls)
    assert not any("commit" in cmd for cmd in git_calls)


def test_init_memory_dirty_agents_without_dependent_shim_change_is_noop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root, _home_root, _config_dir = prepare_project(tmp_path, monkeypatch)
    (project_root / "sase.yml").unlink()
    agents_content = "# Project Instructions\n\nUse the project rules.\n"
    write(project_root / "AGENTS.md", agents_content)
    assert run_handler() == 0
    git_calls = install_successful_git(
        monkeypatch,
        project_root,
        status_stdout=b" M AGENTS.md\0",
    )
    before_hook = MagicMock(return_value=True)
    monkeypatch.setattr(_init_memory_apply, "run_before_commit_hook", before_hook)

    assert run_handler(no_commit=False) == 0

    before_hook.assert_not_called()
    assert not any("add" in cmd for cmd in git_calls)
    assert not any("commit" in cmd for cmd in git_calls)


def test_init_memory_generated_agents_output_is_not_a_foldable_trigger(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root, _home_root, _config_dir = prepare_project(tmp_path, monkeypatch)
    assert run_handler() == 0
    write(project_root / "AGENTS.md", "# Uncommitted custom instructions\n")
    git_calls = install_successful_git(
        monkeypatch,
        project_root,
        status_stdout=b" M AGENTS.md\0",
    )
    before_hook = MagicMock(return_value=True)
    monkeypatch.setattr(_init_memory_apply, "run_before_commit_hook", before_hook)

    assert run_handler(no_commit=False, message="must not be used") == 1

    before_hook.assert_not_called()
    assert not any("add" in cmd for cmd in git_calls)
    assert not any("commit" in cmd for cmd in git_calls)


def test_init_memory_folds_memory_dirty_preserves_conventional_message(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root, _home_root, _config_dir = prepare_project(tmp_path, monkeypatch)
    write(
        project_root / "sase" / "memory" / "new_note.md",
        short_note("# New Memory\n\nNew memory."),
    )
    git_calls = install_successful_git(
        monkeypatch,
        project_root,
        status_stdout=b"A  sase/memory/new_note.md\0",
    )
    monkeypatch.setattr(_init_memory_apply, "run_before_commit_hook", lambda cwd: True)

    assert (
        run_handler(
            no_commit=False,
            message="feat(memory): add obsidian note",
        )
        == 0
    )

    commit_calls = [cmd for cmd in git_calls if "commit" in cmd and "-m" in cmd]
    message = commit_calls[0][commit_calls[0].index("-m") + 1]
    assert message == "feat(memory): add obsidian note\n\nSASE_TYPE=memory"


def test_init_memory_folds_memory_dirty_with_tty_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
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
    monkeypatch.setattr(_init_memory_apply, "_stdin_is_tty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda: "document obsidian vault workflow")

    assert run_handler(no_commit=False) == 0

    commit_calls = [cmd for cmd in git_calls if "commit" in cmd and "-m" in cmd]
    message = commit_calls[0][commit_calls[0].index("-m") + 1]
    assert (
        message == "docs(memory): document obsidian vault workflow\n\nSASE_TYPE=memory"
    )


def test_init_memory_memory_dirty_non_tty_without_message_refuses(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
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
    before_hook = MagicMock(return_value=True)
    monkeypatch.setattr(_init_memory_apply, "run_before_commit_hook", before_hook)
    monkeypatch.setattr(_init_memory_apply, "_stdin_is_tty", lambda: False)

    assert run_handler(no_commit=False) == 1

    before_hook.assert_not_called()
    assert not any("add" in cmd for cmd in git_calls)
    assert not any("commit" in cmd for cmd in git_calls)


def test_init_memory_memory_dirty_empty_prompt_aborts_before_staging(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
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
    monkeypatch.setattr(_init_memory_apply, "run_before_commit_hook", MagicMock())
    monkeypatch.setattr(_init_memory_apply, "_stdin_is_tty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda: "")

    assert run_handler(no_commit=False) == 1

    assert not any("add" in cmd for cmd in git_calls)
    assert not any("commit" in cmd for cmd in git_calls)


def test_init_memory_memory_dirty_eof_prompt_aborts_before_staging(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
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
    monkeypatch.setattr(_init_memory_apply, "run_before_commit_hook", MagicMock())
    monkeypatch.setattr(_init_memory_apply, "_stdin_is_tty", lambda: True)

    def raise_eof() -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", raise_eof)

    assert run_handler(no_commit=False) == 1

    assert not any("add" in cmd for cmd in git_calls)
    assert not any("commit" in cmd for cmd in git_calls)
