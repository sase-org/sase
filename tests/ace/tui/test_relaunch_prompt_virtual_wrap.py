"""Tests for relaunch prompt loading in sase's TUI."""

from __future__ import annotations

from unittest.mock import Mock, patch

from sase.ace.tui.actions.agent_workflow._entry_points import EntryPointsMixin
from sase.ace.tui.actions.agent_workflow._types import RelaunchOperation
from sase.ace.tui.widgets.prompt_input_bar import PromptInputBar


class _RelaunchApp(EntryPointsMixin):
    """Small test double for the EntryPointsMixin relaunch path."""

    def __init__(self) -> None:
        self.mounted: PromptInputBar | None = None
        self.unmounted = False

    def _unmount_prompt_bar(self) -> None:
        self.unmounted = True

    def mount(self, widget: PromptInputBar) -> None:
        self.mounted = widget


@patch("subprocess.run")
def test_edit_and_relaunch_agent_preserves_raw_prompt_without_prettier(
    mock_run: Mock,
) -> None:
    app = _RelaunchApp()
    raw_prompt = "first   line with spacing\nsecond line " + ("very-long " * 12)

    app._edit_and_relaunch_agent(
        raw_prompt,
        "/tmp/project/project.sase",
        "branch",
        False,
    )

    assert app.unmounted is True
    assert app.mounted is not None
    assert app.mounted._initial_value == raw_prompt
    mock_run.assert_not_called()


@patch("subprocess.run")
def test_kill_and_edit_captures_live_labels_from_initial_prompt_only(
    mock_run: Mock,
) -> None:
    app = _RelaunchApp()
    raw_prompt = (
        'sase artifact create -p "<absolute-report-path>" -l '
        '"research:<repo-relative-report-path>"\n'
        "Repeat <absolute-report-path>; keep `<inline-example>` literal.\n"
        "```text\n<fenced-example>\n```"
    )

    app._edit_and_relaunch_agent(
        raw_prompt,
        "/tmp/project/project.sase",
        "branch",
        False,
        relaunch_operation=RelaunchOperation("test relaunch"),
    )

    assert app.mounted is not None
    assert app.mounted._stack.inherited_placeholder_labels == frozenset(
        {"absolute-report-path", "repo-relative-report-path"}
    )
    assert app.mounted._stack.agent_texts == [raw_prompt]
    mock_run.assert_not_called()


@patch("subprocess.run")
def test_bulk_kill_and_edit_captures_labels_in_pane_order_and_keeps_separators(
    mock_run: Mock,
) -> None:
    app = _RelaunchApp()
    first = (
        "---\ninput:\n  service: word\n---\n"
        'sase artifact create -p "<absolute-report-path>" -l '
        '"research:<repo-relative-report-path>"\nembedded --- remains here'
    )
    second = "%id:!worker\nFollow up with <new-label>"

    app._edit_and_relaunch_agents_bulk(
        [first, second],
        "/tmp/project/project.sase",
        "branch",
        False,
        relaunch_operation=RelaunchOperation("test bulk relaunch"),
    )

    assert app.mounted is not None
    assert app.mounted._stack.agent_texts == [first, second]
    assert app.mounted._stack.inherited_placeholder_labels == frozenset(
        {"absolute-report-path", "repo-relative-report-path", "new-label"}
    )
    mock_run.assert_not_called()


@patch("subprocess.run")
def test_ordinary_prompt_recovery_does_not_capture_placeholder_labels(
    mock_run: Mock,
) -> None:
    app = _RelaunchApp()

    app._edit_and_relaunch_agent(
        "Use <same-command>",
        "/tmp/project/project.sase",
        "branch",
        False,
    )

    assert app.mounted is not None
    assert app.mounted._stack.inherited_placeholder_labels == frozenset()
    mock_run.assert_not_called()
