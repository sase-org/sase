"""Gate-turn state semantics shared by storage and cleanup."""

from __future__ import annotations

from sase.agent.status_buckets import (
    HANDOFF_SETTLED_STATUSES,
    PLAN_EXECUTION_FAILED_STATUSES,
    status_bucket_for_values,
)
from sase.monitor_state import MONITOR_STATE_BUCKETS
from sase.turns.state import (
    TurnStateConfig,
    is_real_turn_member,
    is_turn_member_role,
    turn_state_bucket,
)

GATE_AGENT_SESSION_ROLE = "gate"
CUSTOM_GATE_KIND = "custom"
GATE_GLYPH = "⋔"
GATE_SETTLED_GLYPH_COLOR = "#9E9E9E"
GATE_FAILURE_GLYPH_COLOR = "#FF5F5F"
GATE_STATE_BUCKETS: dict[str, str] = {
    "pending": "Stopped",
    "settling": "Running",
    **MONITOR_STATE_BUCKETS,
    "answered": "Done",
}
TERMINAL_GATE_STATES = frozenset(
    {"answered", "completed", "failed", "timeout", "stopped", "lost"}
)

_GATE_STATE_CONFIG = TurnStateConfig(
    agent_session_role=GATE_AGENT_SESSION_ROLE,
    buckets=GATE_STATE_BUCKETS,
)


def _gate_state_bucket(gate_state: str | None) -> str:
    """Return the display bucket for ``gate_state``."""
    return turn_state_bucket(gate_state, _GATE_STATE_CONFIG)


def gate_member_status_bucket(
    gate_state: str | None,
    status: str | None,
    *,
    gate_kind: str | None,
    has_execution_failure: bool = False,
) -> str:
    """Return the display bucket for a gate member row showing *status*.

    A gate that settled into a handoff status (an approved plan, an answered
    question) launched a successor instead of finishing, so the row keeps the
    ``Running`` bucket its status implies.  Every other state -- pending,
    settling, rejected, cancelled, timed out, failed -- keeps the bucket its
    gate state implies.

    A custom gate's labels are free text from its author, so they never pick
    the bucket: only its gate state does.  ``gate_kind`` is required so that a
    caller cannot forget it and read such a label as a handoff.

    A non-terminal gate with a persisted execution failure stays in the
    awaiting-human bucket (``Stopped``, the same bucket as ``pending``)
    instead of ``Running``: it is recoverable and still owns its workspace,
    so it must not look terminal or still-running.
    """
    if gate_kind != CUSTOM_GATE_KIND:
        if status in PLAN_EXECUTION_FAILED_STATUSES:
            return "Failed"
        if status in HANDOFF_SETTLED_STATUSES:
            return status_bucket_for_values(status)
    if has_execution_failure and not gate_state_is_terminal(gate_state):
        return _gate_state_bucket("pending")
    return _gate_state_bucket(gate_state)


def gate_prompt_requests_followup(next_action: object) -> bool:
    """Return whether a gate's metadata prompt asks for a follow-up agent.

    Any nonempty prompt counts, even one that is only whitespace, because
    settlement launches it.  Ask this of ``agent_meta.json`` only: a done
    marker never carries the prompt.
    """
    return isinstance(next_action, str) and next_action != ""


def gate_ended_session(
    *,
    gate_kind: str | None,
    gate_state: str | None,
    followup_requested: bool | None,
    followup_outcome: str | None,
    followup_agent: str | None,
    followup_error: str | None,
) -> bool:
    """Return whether an answered custom gate left its session with no work.

    Settlement publishes the terminal gate state before it launches a
    follow-up, so a missing outcome alone proves nothing.  The gate must also
    be known to have requested none; ``None`` means the loader cannot tell.
    """
    return (
        gate_kind == CUSTOM_GATE_KIND
        and gate_state in {"answered", "completed"}
        and followup_requested is False
        and not (followup_outcome or followup_agent or followup_error)
    )


def gate_state_is_terminal(gate_state: str | None) -> bool:
    """Return whether ``gate_state`` has reached a terminal outcome."""
    return gate_state in TERMINAL_GATE_STATES


def _is_gate_member_role(
    agent_session_role: str | None,
    role_suffix: str | None = None,
) -> bool:
    """Return whether metadata identifies a gate turn member."""
    return is_turn_member_role(
        agent_session_role,
        role_suffix,
        config=_GATE_STATE_CONFIG,
    )


def is_real_gate_member(agent_session_role: str | None, gate_id: str | None) -> bool:
    """Return whether metadata identifies a durable gate-turn member."""
    return _is_gate_member_role(agent_session_role) and is_real_turn_member(
        agent_session_role, gate_id, config=_GATE_STATE_CONFIG
    )


__all__ = [
    "CUSTOM_GATE_KIND",
    "GATE_AGENT_SESSION_ROLE",
    "GATE_FAILURE_GLYPH_COLOR",
    "GATE_GLYPH",
    "GATE_SETTLED_GLYPH_COLOR",
    "GATE_STATE_BUCKETS",
    "TERMINAL_GATE_STATES",
    "gate_ended_session",
    "gate_member_status_bucket",
    "gate_prompt_requests_followup",
    "gate_state_is_terminal",
    "is_real_gate_member",
]
