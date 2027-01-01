"""Conversion and relationship helpers for agent cleanup targets."""

from __future__ import annotations

from sase.plan_chain import (
    agent_session_parallel_value,
)

from collections.abc import Iterable
from typing import Any

from sase.core.agent_cleanup_wire import (
    DISMISSABLE_STATUSES,
    AgentCleanupIdentityWire,
    AgentCleanupTargetWire,
)


def _iso_or_none(value: Any) -> str | None:
    if value is None:
        return None
    isoformat = getattr(value, "isoformat", None)
    if callable(isoformat):
        return str(isoformat())
    return str(value)


def agent_cleanup_status(agent: Any) -> str:
    """Return the status word that decides whether *agent* is killed or dismissed.

    A monitor's stop label is free text, so a row that shows one says nothing
    about whether work is left. For a settled monitor, and for a session row
    that shows its label, return ``DONE`` or ``FAILED`` from the row's status
    bucket. Every other row keeps its own status: a running, settling, held or
    hijacked monitor, a session whose follow-up is launching, and any row from
    another machine. Pure: reads only fields already on the row.
    """
    status = str(getattr(agent, "status", ""))
    monitor_state = getattr(agent, "monitor_state", None)
    if not monitor_state or getattr(agent, "fleet_origin_alias", None):
        return status

    from sase.monitor_session_end import monitor_row_is_settling
    from sase.monitor_state import monitor_state_is_terminal

    if not monitor_state_is_terminal(monitor_state) or monitor_row_is_settling(agent):
        return status
    if not getattr(agent, "is_monitor", False) and (
        getattr(agent, "is_child_row", False)
        or status != getattr(agent, "monitor_stop_status", None)
    ):
        return status

    from sase.agent.status_buckets import agent_status_bucket

    return {"Done": "DONE", "Failed": "FAILED"}.get(agent_status_bucket(agent), status)


def agent_is_dismissable(agent: Any) -> bool:
    """Return whether *agent*'s work is over, so cleanup dismisses it."""
    return agent_cleanup_status(agent) in DISMISSABLE_STATUSES


def agent_to_cleanup_target(agent: Any) -> AgentCleanupTargetWire:
    """Convert a TUI ``Agent`` object into cleanup planner wire data."""

    agent_type_value = getattr(agent.agent_type, "value", agent.agent_type)
    raw_suffix = agent.raw_suffix
    artifacts_dir = agent.artifacts_dir
    if artifacts_dir is None:
        get_artifacts_dir = getattr(agent, "get_artifacts_dir", None)
        if callable(get_artifacts_dir):
            artifacts_dir = get_artifacts_dir()
    return AgentCleanupTargetWire(
        identity=AgentCleanupIdentityWire(
            agent_type=str(agent_type_value),
            cl_name=str(agent.cl_name),
            raw_suffix=raw_suffix,
        ),
        agent_type=str(agent_type_value),
        status=agent_cleanup_status(agent),
        pid=agent.pid,
        workflow=agent.workflow,
        parent_workflow=agent.parent_workflow,
        parent_timestamp=agent.parent_timestamp,
        raw_suffix=raw_suffix,
        project_file=agent.project_file,
        artifacts_dir=artifacts_dir,
        from_patch=bool(getattr(agent, "_from_patch", False)),
        workspace=agent.effective_workspace_num,
        tribe=agent.tribe,
        agent_clan=agent.agent_clan,
        agent_clan_generation=agent.agent_clan_generation,
        agent_name=agent.agent_name,
        display_name=agent.display_name,
        start_time=_iso_or_none(agent.start_time),
        stop_time=_iso_or_none(agent.stop_time),
        is_workflow_child=agent.is_workflow_child,
        agent_session_parallel=bool(agent_session_parallel_value(agent)),
        appears_as_agent=agent.appears_as_agent,
        step_type=agent.step_type,
        monitor_id=getattr(agent, "monitor_id", None),
        is_live_monitor=bool(
            getattr(agent, "is_monitor", False)
            and getattr(agent, "monitor_state", None) == "running"
        ),
        runner_is_live=bool(getattr(agent, "runner_is_live", False)),
    )


def agents_to_cleanup_targets(
    agents: Iterable[Any],
) -> tuple[AgentCleanupTargetWire, ...]:
    """Convert an iterable of TUI ``Agent`` objects to cleanup target wires."""

    return tuple(agent_to_cleanup_target(agent) for agent in agents)


def is_workflow_child(target: AgentCleanupTargetWire) -> bool:
    """True for any child row: workflow steps, agent-session members, and monitors.

    The wire's ``is_workflow_child`` flag is a historical alias for this
    broader predicate. New cascade-only decisions must use
    :func:`is_workflow_step_child` instead.
    """
    return (
        target.is_workflow_child
        or target.parent_workflow is not None
        or target.parent_timestamp is not None
    )


def is_workflow_step_child(target: AgentCleanupTargetWire) -> bool:
    """True only for a workflow step child covered by its parent's cascade.

    Agent-session members and monitor named procs carry a ``parent_timestamp`` but
    are independent agent rows with their own PID, artifacts, and dismissal
    record.
    """
    return target.parent_workflow is not None
