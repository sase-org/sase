"""The ``↑worker`` mark of a turn that asked for a role while it ran.

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

from typing import Any

from sase.agent.status_buckets import PRE_RUN_WAIT_STATUSES
from sase.core.runner_slots.role_grant import read_role_grant

from ..models.agent import Agent
from ..models.agent_session_members import (
    agent_row_is_in_flight,
    concrete_agent_session_turn_rows,
    current_agent_session_turn_row,
    is_sequential_agent_session_container,
)

ROLE_GRANT_COLOR = "#5FD7AF"


def role_grant_turn(agent: Agent) -> tuple[Agent, dict[str, Any], bool] | None:
    """Return the turn that *agent*'s row stands for, if it asked for a role.

    The result is the turn, its grant record, and whether the turn is still
    going. A session's row stands for its current turn, or for its last one once
    nothing is going. A clan's row stands for no turn.
    """
    if agent.is_clan_container or agent.is_named_proc or agent.is_workflow_step_child:
        return None
    turn = _current_turn(agent)
    if turn.role_grant is None and turn.is_workflow_step_child:
        # A workflow's own step can stand in for the row that carries the record.
        turn = agent
    grant = read_role_grant({"role_grant": turn.role_grant})
    if grant is None:
        return None
    going = agent_row_is_in_flight(turn) or turn.status in PRE_RUN_WAIT_STATUSES
    return turn, grant, going


def _current_turn(agent: Agent) -> Agent:
    if agent.wait_display_source is not None:
        return agent.wait_display_source
    if not is_sequential_agent_session_container(agent):
        return agent
    current = current_agent_session_turn_row(agent)
    if current is not None:
        return current
    return next(
        (
            turn
            for turn in reversed(concrete_agent_session_turn_rows(agent))
            if not turn.is_monitor and not turn.is_gate
        ),
        agent,
    )


def role_row_mark(agent: Agent) -> tuple[str, str] | None:
    """Return the row's mark and its style, bold only while the role is held."""
    found = role_grant_turn(agent)
    if found is None:
        return None
    _turn, grant, going = found
    if not going or grant.get("ended_at"):
        return None
    weight = "bold " if grant.get("granted_at") else ""
    return f"↑{grant['role']}", f"{weight}{ROLE_GRANT_COLOR}"


__all__ = ["ROLE_GRANT_COLOR", "role_grant_turn", "role_row_mark"]
