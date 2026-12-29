"""Plain-language monitor sentences: name, progress, follow-up, wrapper line."""

from __future__ import annotations

from typing import Any

import pytest

from sase.monitor.presentation import (
    monitor_followup_story,
    monitor_name,
    monitor_progress_sentence,
)
from sase.monitor.unwrapped_log import (
    format_unwrapped_log_line,
    split_unwrapped_log_line,
)


@pytest.mark.parametrize(
    ("label", "command", "text", "source", "whole"),
    [
        ("athena hourly backup", "until ssh athena; do :; done", None, "label", False),
        # The default label is only the command's first word.
        ("just", "just check", "just check", "command", True),
        (None, "just check", "just check", "command", True),
        ("  ", "\nset -e\njust check\n", "set -e …", "command", False),
        ("just check", "just check", "just check", "label", True),
        # A compact row has no command yet, so its label stands as it is.
        ("until", None, "until", "label", False),
        (None, "  ", "demo--mon", "fallback", False),
    ],
)
def test_monitor_name(
    label: str | None, command: str | None, text: str | None, source: str, whole: bool
) -> None:
    name = monitor_name(label, command, fallback="demo--mon")

    assert name.text == (text or label)
    assert name.source == source
    assert name.is_whole_command is whole


@pytest.mark.parametrize(
    ("facts", "text", "tone"),
    [
        (
            {
                "monitor_state": "running",
                "elapsed": "7m53s",
                "limit": "3h",
                "deadline": "13:14",
            },
            "Running for 7m53s · gives up after 3h, at 13:14",
            "active",
        ),
        (
            {
                "monitor_state": "running",
                "elapsed": "2h30m",
                "limit": "3h",
                "deadline": "13:14",
                "idle_limit": "10m",
                "near_limit": True,
            },
            "Running for 2h30m · gives up after 3h, at 13:14"
            " or after 10m without output",
            "warning",
        ),
        (
            {"monitor_state": "running", "idle_limit": "10m"},
            "Running · gives up after 10m without output",
            "active",
        ),
        ({"monitor_state": "running"}, "Running", "active"),
        ({"monitor_state": "staged", "elapsed": "5m"}, "Waiting to start.", "neutral"),
        (
            {"monitor_state": "held", "elapsed": "5m"},
            "Never ran. The handoff needs re-adoption.",
            "warning",
        ),
        (
            {"monitor_state": "completed", "elapsed": "23m", "limit": "3h"},
            "Finished in 23m (limit 3h)",
            "success",
        ),
        (
            {"monitor_state": "completed", "elapsed": "1h35m", "profile": "verify"},
            "Required checks passed in 1h35m",
            "success",
        ),
        (
            {"monitor_state": "failed", "elapsed": "12m", "exit_code": 1},
            "Failed with exit code 1 after 12m",
            "failure",
        ),
        ({"monitor_state": "failed"}, "Failed", "failure"),
        (
            {"monitor_state": "timeout", "elapsed": "3h"},
            "Timed out after 3h",
            "failure",
        ),
        (
            {"monitor_state": "stopped", "elapsed": "5m"},
            "Stopped by request after 5m",
            "neutral",
        ),
        (
            {"monitor_state": "lost", "elapsed": "12m"},
            "Lost after 12m. The result is unknown.",
            "failure",
        ),
        ({"monitor_state": "paused"}, "Reported state: paused", "neutral"),
        ({"monitor_state": None}, "No state reported yet.", "neutral"),
    ],
)
def test_monitor_progress_sentence(facts: dict[str, Any], text: str, tone: str) -> None:
    sentence = monitor_progress_sentence(**facts)

    assert (sentence.text, sentence.tone) == (text, tone)


@pytest.mark.parametrize(
    ("facts", "text", "shows_action"),
    [
        (
            {
                "monitor_state": "running",
                "next_action": "Land it",
                "next_model": "opus@high",
                "policy_digest": "abc",
            },
            "Planned follow-up on opus@high",
            True,
        ),
        (
            {"monitor_state": "running", "next_action": "Land it"},
            "Planned follow-up on the inherited model",
            True,
        ),
        (
            {"monitor_state": "running", "profile": "verify", "policy_digest": "abc"},
            "A failure or timeout starts recovery. Success needs no follow-up.",
            False,
        ),
        # An explicit action replaces the recovery-only branches of ``verify``.
        (
            {"monitor_state": "running", "profile": "verify", "next_action": "Reply"},
            "Planned follow-up on the inherited model",
            True,
        ),
        (
            {
                "monitor_state": "running",
                "profile": "verify",
                "completion_ref": "cci:1",
                "next_action": "Repair it",
            },
            "SASE can finish eligible work on success. Otherwise it requests recovery.",
            True,
        ),
        (
            {"monitor_state": "running", "policy_digest": "abc"},
            "Next step depends on the result",
            False,
        ),
        ({"monitor_state": "running"}, "No follow-up requested", False),
        (
            {"monitor_state": "completed", "next_action": "Land it", "settling": True},
            "Deciding what happens next",
            False,
        ),
        (
            {"monitor_state": "completed", "next_action": "Land it"},
            "No follow-up recorded",
            False,
        ),
        ({"monitor_state": "completed"}, "No follow-up requested", False),
        (
            {
                "monitor_state": "stopped",
                "next_action": "Land it",
                "followup_outcome": "suppressed",
            },
            "No follow-up started",
            False,
        ),
        # A restart or an interruption can still have been continued.
        (
            {
                "monitor_state": "lost",
                "next_action": "Land it",
                "next_model": "opus@high",
                "followup_agent": "demo--2",
                "followup_outcome": "launched",
            },
            "Continued by demo--2 on opus@high",
            False,
        ),
        (
            {
                "monitor_state": "completed",
                "followup_agent": "demo--2",
                "followup_outcome": "launched-degraded",
                "followup_degraded_reason": "workspace claim lost",
            },
            "Continued by demo--2 (workspace claim lost)",
            False,
        ),
        (
            {
                "monitor_state": "completed",
                "next_action": "Land it",
                "followup_agent": "demo--2",
                "followup_outcome": "not-launchable",
                "followup_error": "workspace missing",
            },
            "Needs attention: workspace missing",
            False,
        ),
        (
            {
                "monitor_state": "completed",
                "next_action": "Repair it",
                "followup_outcome": "host-completed",
                "host_completion_message": "Landed abc123",
            },
            "Landed abc123",
            False,
        ),
        (
            {
                "monitor_state": "completed",
                "host_completion_status": "completed_by_host",
            },
            "Completed by host",
            False,
        ),
        (
            {"monitor_state": "completed", "host_completion_status": "finalizing"},
            "Finalizing",
            False,
        ),
        (
            {"monitor_state": "held", "next_action": "Land it"},
            "On hold until the handoff is adopted",
            False,
        ),
    ],
)
def test_monitor_followup_story(
    facts: dict[str, Any], text: str, shows_action: bool
) -> None:
    story = monitor_followup_story(**facts)

    assert story.sentence.text == text
    assert (story.instructions_label is not None) is shows_action


def test_recovery_instructions_are_labelled_for_prepared_completion() -> None:
    story = monitor_followup_story(
        monitor_state="running", completion_ref="cci:1", next_action="Repair it"
    )

    assert story.instructions_label == "Recovery instructions"


def test_split_unwrapped_log_line_takes_only_a_complete_first_line() -> None:
    notice = format_unwrapped_log_line("monitor.tool_wrap is off")

    assert split_unwrapped_log_line(notice) == (notice.rstrip("\n"), "")
    assert split_unwrapped_log_line(f"{notice}\x1b[31mred\x1b[0m\n{notice}") == (
        notice.rstrip("\n"),
        f"\x1b[31mred\x1b[0m\n{notice}",
    )
    assert split_unwrapped_log_line(notice.replace("\n", "\r\n") + "x") == (
        notice.rstrip("\n"),
        "x",
    )
    for output in (
        "",
        "ordinary output\n",
        f"first\n{notice}",
        "sase: running unwrapped\n",
        "sase: running unwrapped (cut off",
        "sase: running unwrapped (reason) and more\n",
    ):
        assert split_unwrapped_log_line(output) == (None, output)
