"""Tests for mark_hooks_as_killed, kill_running_processes_for_hooks, and kill_and_persist_all_running_processes."""

import os
from unittest.mock import MagicMock, patch

import pytest
from sase.ace.patch import Patch, HookEntry, HookStatusLine
from sase.ace.hooks.processes import (
    kill_and_persist_all_running_processes,
    kill_running_processes_for_hooks,
    mark_hooks_as_killed,
)

_PROJECT_FILE = "/tmp/projects/proj/proj.sase"


def _make_hook_with_status_lines(
    command: str,
    status_lines: list[HookStatusLine],
) -> HookEntry:
    """Helper function to create a HookEntry with multiple status lines."""
    return HookEntry(command=command, status_lines=status_lines)


def test_mark_hooks_as_killed_sets_dead_status() -> None:
    """Test that mark_hooks_as_killed sets status to DEAD with description."""
    # Create a hook with RUNNING status and running_process suffix_type
    status_line = HookStatusLine(
        commit_entry_num="2",
        timestamp="251231_120000",
        status="RUNNING",
        duration=None,
        suffix="12345",  # PID
        suffix_type="running_process",
    )
    hook = _make_hook_with_status_lines("make test", [status_line])

    # Build killed_processes list matching what kill_running_hook_processes returns
    killed_processes = [(hook, status_line, 12345)]

    # Call mark_hooks_as_killed with description
    result = mark_hooks_as_killed(
        [hook], killed_processes, "Killed hook running on reverted Patch."
    )

    # Verify the result
    assert len(result) == 1
    result_hook = result[0]
    assert result_hook.command == "make test"
    assert result_hook.status_lines is not None
    assert len(result_hook.status_lines) == 1

    result_sl = result_hook.status_lines[0]
    # Status should be changed to DEAD
    assert result_sl.status == "DEAD"
    # suffix_type should be changed to killed_process
    assert result_sl.suffix_type == "killed_process"
    # Other fields should be preserved
    assert result_sl.commit_entry_num == "2"
    assert result_sl.timestamp == "251231_120000"
    # Suffix should now include PID and description with timestamp
    assert result_sl.suffix is not None
    assert result_sl.suffix.startswith("12345 | [")
    assert "Killed hook running on reverted Patch." in result_sl.suffix


# Tests for kill_running_processes_for_hooks


def test_kill_running_processes_for_hooks_empty_hooks() -> None:
    """Test kill_running_processes_for_hooks with None hooks."""
    result = kill_running_processes_for_hooks(None, {0}, project_file=_PROJECT_FILE)
    assert result == 0


def test_kill_running_processes_for_hooks_out_of_range_index() -> None:
    """Test kill_running_processes_for_hooks with out-of-range indices."""
    hook = HookEntry(command="make test")
    result = kill_running_processes_for_hooks(
        [hook], {5, -1, 100}, project_file=_PROJECT_FILE
    )
    assert result == 0


def test_kill_running_processes_for_hooks_no_status_lines() -> None:
    """Test kill_running_processes_for_hooks with hooks that have no status lines."""
    hook = HookEntry(command="make test")
    result = kill_running_processes_for_hooks([hook], {0}, project_file=_PROJECT_FILE)
    assert result == 0


def test_kill_running_processes_for_hooks_no_running_suffix() -> None:
    """Test kill_running_processes_for_hooks with non-running status lines."""
    # Hook with PASSED status (not running)
    status_line = HookStatusLine(
        commit_entry_num="1",
        timestamp="251231_120000",
        status="PASSED",
        duration="1m23s",
        suffix=None,
        suffix_type=None,
    )
    hook = _make_hook_with_status_lines("make test", [status_line])
    result = kill_running_processes_for_hooks([hook], {0}, project_file=_PROJECT_FILE)
    assert result == 0


def test_kill_running_processes_for_hooks_finds_running_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test kill_running_processes_for_hooks kills running_agent hooks."""
    # Track killpg calls
    killed_pids: list[int] = []

    def mock_killpg(pid: int, sig: int) -> None:
        killed_pids.append(pid)

    monkeypatch.setattr(os, "killpg", mock_killpg)

    # Hook with running_agent suffix_type (format: <agent>-<PID>-<timestamp>)
    status_line = HookStatusLine(
        commit_entry_num="1",
        timestamp="251231_120000",
        status="RUNNING",
        duration=None,
        suffix="fix_hook-67890-251231_130000",  # agent-PID-timestamp format
        suffix_type="running_agent",
    )
    hook = _make_hook_with_status_lines("make test", [status_line])

    result = kill_running_processes_for_hooks([hook], {0}, project_file=_PROJECT_FILE)
    assert result == 1
    assert 67890 in killed_pids


def test_kill_running_processes_for_hooks_handles_process_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test kill_running_processes_for_hooks handles ProcessLookupError."""

    def mock_killpg(pid: int, sig: int) -> None:
        raise ProcessLookupError("No such process")

    monkeypatch.setattr(os, "killpg", mock_killpg)

    # Hook with running_process suffix_type
    status_line = HookStatusLine(
        commit_entry_num="1",
        timestamp="251231_120000",
        status="RUNNING",
        duration=None,
        suffix="12345",  # PID
        suffix_type="running_process",
    )
    hook = _make_hook_with_status_lines("make test", [status_line])

    # Should still count as 1 (handled) even though process is dead
    result = kill_running_processes_for_hooks([hook], {0}, project_file=_PROJECT_FILE)
    assert result == 1


# Tests for kill_and_persist_all_running_processes


@patch("sase.ace.hooks.persistence.update_patch_hooks_field")
@patch("sase.ace.hooks.processes.mark_hooks_as_killed")
@patch("sase.ace.hooks.processes.kill_running_mentor_processes")
@patch("sase.ace.hooks.processes.kill_running_agent_processes")
@patch("sase.ace.hooks.processes.kill_running_hook_processes")
def test_kill_and_persist_with_running_hooks(
    mock_kill_hooks: MagicMock,
    mock_kill_agents: MagicMock,
    mock_kill_mentors: MagicMock,
    mock_mark_killed: MagicMock,
    mock_update_hooks: MagicMock,
) -> None:
    """Test kill_and_persist persists hook updates when hooks are killed."""
    status_line = HookStatusLine(
        commit_entry_num="1",
        timestamp="260101_120000",
        status="RUNNING",
        suffix="12345",
        suffix_type="running_process",
    )
    hook = HookEntry(command="make test", status_lines=[status_line])
    mock_kill_hooks.return_value = [(hook, status_line, 12345)]
    mock_kill_agents.return_value = ([], [])
    mock_kill_mentors.return_value = []

    updated_hooks = [MagicMock()]
    mock_mark_killed.return_value = updated_hooks

    patch = MagicMock(spec=Patch)
    patch.hooks = [hook]
    patch.comments = None
    patch.mentors = None

    log_messages: list[str] = []
    kill_and_persist_all_running_processes(
        patch,
        "/fake/project.sase",
        "test_cl",
        "Killed for test",
        log_fn=log_messages.append,
    )

    mock_mark_killed.assert_called_once_with(
        [hook], [(hook, status_line, 12345)], "Killed for test"
    )
    mock_update_hooks.assert_called_once_with(
        "/fake/project.sase", "test_cl", updated_hooks
    )
    assert any("hook process" in msg for msg in log_messages)


@patch("sase.ace.hooks.persistence.update_patch_hooks_field")
@patch("sase.ace.hooks.processes.mark_hook_agents_as_killed")
@patch("sase.ace.comments.operations.update_patch_comments_field")
@patch("sase.ace.comments.operations.mark_comment_agents_as_killed")
@patch("sase.ace.hooks.processes.kill_running_mentor_processes")
@patch("sase.ace.hooks.processes.kill_running_agent_processes")
@patch("sase.ace.hooks.processes.kill_running_hook_processes")
def test_kill_and_persist_with_running_agents(
    mock_kill_hooks: MagicMock,
    mock_kill_agents: MagicMock,
    mock_kill_mentors: MagicMock,
    mock_mark_comment_agents: MagicMock,
    mock_update_comments: MagicMock,
    mock_mark_hook_agents: MagicMock,
    mock_update_hooks: MagicMock,
) -> None:
    """Test kill_and_persist persists agent updates when agents are killed."""
    hook_sl = HookStatusLine(
        commit_entry_num="1",
        timestamp="260101_120000",
        status="RUNNING",
        suffix="fix_hook-12345-260101_120000",
        suffix_type="running_agent",
    )
    hook = HookEntry(command="make test", status_lines=[hook_sl])
    comment_entry = MagicMock()

    mock_kill_hooks.return_value = []
    mock_kill_agents.return_value = ([(hook, hook_sl, 12345)], [(comment_entry, 67890)])
    mock_kill_mentors.return_value = []

    mock_mark_hook_agents.return_value = [MagicMock()]
    mock_mark_comment_agents.return_value = [MagicMock()]

    patch = MagicMock(spec=Patch)
    patch.hooks = [hook]
    patch.comments = [comment_entry]
    patch.mentors = None

    kill_and_persist_all_running_processes(
        patch, "/fake/project.sase", "test_cl", "Killed for test"
    )

    mock_mark_hook_agents.assert_called_once()
    mock_update_hooks.assert_called_once()
    mock_mark_comment_agents.assert_called_once()
    mock_update_comments.assert_called_once()
