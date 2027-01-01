"""Rules for whether a finished monitor also finished its agent session.

Kept out of :mod:`sase.monitor_state` because the TUI imports that module
before first paint. Import this one inside the functions that need it.
"""

from __future__ import annotations

from typing import Any

from sase.monitor_state import (
    MONITOR_HOST_COMPLETED_OUTCOME,
    MONITOR_HOST_COMPLETED_STATUS,
    monitor_state_is_terminal,
)


def monitor_ended_session(
    *,
    monitor_state: str | None,
    stopped: bool,
    has_done_marker: bool,
    followup_outcome: str | None,
    followup_agent: str | None,
    followup_error: str | None,
    host_completion_status: str | None,
) -> bool:
    """Return whether a settled monitor left its session successfully finished.

    Either the host completed the session, whatever the command's own result,
    or the command passed and settlement recorded no follow-up. Settlement can
    publish the terminal state and stop time before it launches a follow-up,
    so the second case also needs the done marker, which it writes last.
    """
    if not monitor_state_is_terminal(monitor_state):
        return False
    if isinstance(followup_error, str) and followup_error.strip():
        return False
    if (
        followup_outcome == MONITOR_HOST_COMPLETED_OUTCOME
        or host_completion_status == MONITOR_HOST_COMPLETED_STATUS
    ):
        return True
    return (
        monitor_state == "completed"
        and stopped
        and has_done_marker
        and not (followup_outcome or followup_agent or host_completion_status)
    )


def monitor_row_has_done_marker(row: Any) -> bool:
    """Return whether a monitor's agent row was loaded from its ``done.json``.

    Workflow-state loaders stamp the ``workflow`` agent type, and a bare
    workspace claim proves only that the monitor started.
    """
    agent_type = getattr(row, "agent_type", None)
    return getattr(agent_type, "value", agent_type) == "run" and not getattr(
        row, "from_running_claim", False
    )


def monitor_row_is_settling(row: Any) -> bool:
    """Return whether an agent row's finished monitor may still get a follow-up.

    True while a live supervisor decides, and while recovery has published the
    terminal state but neither the done marker nor any follow-up fact. A lost
    or stopped monitor never gets one. A session row carries only the flag that
    was copied from the monitor it mirrors. Pure: reads only loaded fields.
    """
    if getattr(row, "monitor_settling", False):
        return True
    state = getattr(row, "monitor_state", None)
    return (
        bool(getattr(row, "is_monitor", False))
        and monitor_state_is_terminal(state)
        and state not in {"lost", "stopped"}
        and not monitor_row_has_done_marker(row)
        and not (
            getattr(row, "monitor_followup_outcome", None)
            or getattr(row, "monitor_followup_agent", None)
            or getattr(row, "monitor_followup_error", None)
            or getattr(row, "monitor_host_completion_status", None)
        )
    )
