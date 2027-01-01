"""Unit tests for :func:`sase.monitor_session_end.monitor_ended_session`."""

from __future__ import annotations

from typing import Any

import pytest

from sase.monitor_session_end import monitor_ended_session
from sase.monitor_state import MONITOR_STATE_BUCKETS

_PASSED: dict[str, Any] = {
    "monitor_state": "completed",
    "stopped": True,
    "has_done_marker": True,
    "followup_outcome": None,
    "followup_agent": None,
    "followup_error": None,
    "host_completion_status": None,
}


def _ended(**facts: object) -> bool:
    return monitor_ended_session(**{**_PASSED, **facts})


def test_passed_monitor_without_followup_ends_the_session() -> None:
    assert _ended()


@pytest.mark.parametrize("state", ["completed", "failed"])
@pytest.mark.parametrize(
    "marker",
    [
        {"followup_outcome": "host-completed"},
        {"host_completion_status": "completed_by_host"},
    ],
)
def test_either_host_marker_is_enough(state: str, marker: dict[str, str]) -> None:
    """The host can accept a failed check, and records it before the done marker."""
    assert _ended(monitor_state=state, stopped=False, has_done_marker=False, **marker)
    assert not _ended(monitor_state=state, followup_error="boom", **marker)


@pytest.mark.parametrize(
    "facts",
    [
        {"stopped": False},
        {"has_done_marker": False},
        {"followup_agent": "alpha--1"},
        {"followup_error": "boom"},
        {"host_completion_status": "refused"},
        *(
            {"followup_outcome": outcome}
            for outcome in (
                "launched",
                "launched-degraded",
                "not-launchable",
                "suppressed",
                "hijacked",
            )
        ),
        *(
            {"monitor_state": state}
            for state in (*MONITOR_STATE_BUCKETS, None, "unknown")
            if state != "completed"
        ),
    ],
    ids=str,
)
def test_anything_else_leaves_the_session_open(facts: dict[str, object]) -> None:
    assert not _ended(**facts)
