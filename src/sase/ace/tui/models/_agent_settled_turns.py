"""How a session row reads once its newest monitor or gate turn has settled.

Import this module inside functions: no row needs it before first paint.
"""

from __future__ import annotations

from sase.gate_turn.state import CUSTOM_GATE_KIND, gate_state_is_terminal
from sase.monitor_session_end import (
    monitor_ended_session,
    monitor_row_has_done_marker,
    monitor_row_is_settling,
)
from sase.monitor_state import monitor_state_is_terminal

from ._agent_session_lanes import monitor_row_lane_bucket
from .agent import Agent
from .agent_status import is_resumable_done_status


def row_shows_settled_turn_label(row: Agent) -> bool:
    """Return whether *row*'s status is only a settled monitor or gate's label.

    Such a label is free text, so ``WAITING`` or ``QUEUED`` there says nothing
    about the runner queue. This covers the turn's own row and a session node
    that mirrors it. The node does not carry the gate's kind, but no built-in
    gate settles on a queue status. A node that shows a queued member instead
    has :attr:`Agent.wait_display_source` set.
    """
    return _shows_settled_monitor_label(row) or _shows_settled_gate_label(row)


def _shows_settled_monitor_label(row: Agent) -> bool:
    # The starter and its follow-ups inherit monitor metadata, so a waiting
    # follow-up's own status could match the label. Only a root row mirrors.
    if row.is_gate or (row.is_child_row and not row.is_monitor):
        return False
    return (
        monitor_state_is_terminal(row.monitor_state)
        and row.status == row.monitor_stop_status
        and row.wait_display_source is None
    )


def _shows_settled_gate_label(row: Agent) -> bool:
    if row.is_gate and row.gate_kind != CUSTOM_GATE_KIND:
        return False
    return (
        gate_state_is_terminal(row.gate_state)
        and row.status == row.gate_stop_status
        and row.wait_display_source is None
    )


def _monitor_row_ended_session(row: Agent) -> bool:
    """Return whether one monitor row left its session successfully finished."""
    return (
        row.is_monitor
        and monitor_ended_session(
            monitor_state=row.monitor_state,
            stopped=row.stop_time is not None,
            has_done_marker=monitor_row_has_done_marker(row),
            followup_outcome=row.monitor_followup_outcome,
            followup_agent=row.monitor_followup_agent,
            followup_error=row.monitor_followup_error,
            host_completion_status=row.monitor_host_completion_status,
        )
        and monitor_row_lane_bucket(row) == "Done"
    )


def mirror_monitor_turn(parent: Agent, child: Agent) -> None:
    """Copy a monitor turn's label facts and lane onto its session row.

    A monitor that finished successfully with no follow-up ended the session,
    so the row reads ``DONE``. Epic and legend launch monitors already end on a
    finished status, and a remote peer does not say whether a follow-up is
    coming, so both keep the monitor's label.
    """
    parent.status_bucket = monitor_row_lane_bucket(child)
    parent.monitor_start_status = child.monitor_start_status
    parent.monitor_stop_status = child.monitor_stop_status
    parent.monitor_state = child.monitor_state
    parent.monitor_settling = monitor_row_is_settling(child)
    if (
        _monitor_row_ended_session(child)
        and not is_resumable_done_status(child.status)
        and not (parent.fleet_origin_alias or child.fleet_origin_alias)
    ):
        parent.status = "DONE"
        parent.status_bucket = "Done"
    parent.gate_start_status = None
    parent.gate_stop_status = None
    parent.gate_state = None
    parent.gate_execution_active = False
    parent.gate_finalize_proc_id = None
