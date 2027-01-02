"""How a row reads once its own done marker says the turn was stopped.

SASE stops an agent when its bead is canceled. The kill leaves a failed
workflow and a failed or running ``main`` step behind, but the done marker
knows better and wins. Every helper here is pure and only touches loaded rows.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from sase.agent.status_buckets import (
    CANCELED_STATUS,
    agent_status_bucket,
    stopped_marker_status,
)

if TYPE_CHECKING:
    from .agent import Agent

_KILLED_STEP_ACTIVE_STATUSES = frozenset({"STARTING", "RUNNING", "RETRYING"})


def apply_stopped_done_marker(
    agent: Agent,
    *,
    outcome: str | None,
    status_label: object,
    repeat_stopped: object,
    stop_reason: object = None,
) -> None:
    """Settle *agent* when its done marker records a stop.

    Call this after every other enrichment: stale metadata can still describe
    a running or a pending turn.
    """
    status = stopped_marker_status(
        outcome,
        status_label=status_label,
        repeat_stopped=repeat_stopped,
        turn_state=(
            agent.monitor_state if outcome == "monitored" else agent.gate_state
        ),
    )
    if status is None:
        return
    agent.stop_settled_status = status
    agent.stop_settled_reason = (
        stop_reason if isinstance(stop_reason, str) and stop_reason else None
    )
    show_own_stop(agent)


def show_own_stop(agent: Agent) -> None:
    """Show the stop that *agent*'s own marker recorded, and no error."""
    if agent.stop_settled_status is None:
        return
    agent.status = agent.stop_settled_status
    agent.status_bucket = "Done"
    agent.stop_reason = agent.stop_settled_reason
    agent.error_message = None
    agent.error_is_synthetic = False
    agent.error_traceback = None
    agent.runner_is_live = False


def merge_own_stop(target: Agent, source: Agent) -> None:
    """Keep a recorded stop when two rows of the same turn merge."""
    if source.stop_settled_status is not None:
        target.stop_settled_status = source.stop_settled_status
        target.stop_settled_reason = (
            source.stop_settled_reason or target.stop_settled_reason
        )
    show_own_stop(target)


def turn_was_canceled(agent: Agent) -> bool:
    """Return whether *agent*'s own turn ended because its bead was canceled."""
    return agent.stop_settled_status == CANCELED_STATUS


def settle_killed_main_steps(agents: Iterable[Agent]) -> None:
    """Give each killed ``main`` step the stop that its turn recorded.

    The project is part of the match, because a timestamp is only unique
    within one project. A step that finished keeps its own result.
    """
    from ._agent_status_agent_session import is_main_workflow_agent_step

    rows = tuple(agents)
    stopped = {
        (row.project_file, row.raw_suffix): row
        for row in rows
        if row.stop_settled_status is not None
        and row.raw_suffix
        and not row.is_workflow_step_child
    }
    if not stopped:
        return
    for step in rows:
        if not is_main_workflow_agent_step(step):
            continue
        turn = stopped.get((step.project_file, step.parent_timestamp or ""))
        if turn is None or not (
            step.status in _KILLED_STEP_ACTIVE_STATUSES
            or agent_status_bucket(step) == "Failed"
        ):
            continue
        merge_own_stop(step, turn)
