"""Rows for a session whose last turn was a monitor."""

from __future__ import annotations

from datetime import datetime, timedelta

from sase.ace.tui.models._agent_status_apply import apply_status_overrides
from sase.ace.tui.models.agent import Agent, AgentType
from sase.monitor_state import monitor_state_bucket

_STARTED = datetime(2026, 12, 30, 9, 0, 0)


def monitor_ended_rows(
    name: str = "alpha",
    *,
    label: str = "TESTED",
    state: str = "completed",
    agent_type: AgentType = AgentType.RUNNING,
    clan: str | None = None,
    **monitor_facts: object,
) -> tuple[Agent, Agent]:
    """Return ``(session root, monitor)`` with stale PIDs and no live runner.

    *agent_type* and *monitor_facts* describe the monitor row. Statuses are
    normalized the way the loader does it.
    """
    clan_generation = "20261230080000" if clan else None
    root = Agent(
        agent_type=AgentType.RUNNING,
        cl_name=name,
        project_file="/tmp/projects/proj/proj.sase",
        status="DONE",
        status_bucket="Done",
        start_time=_STARTED,
        stop_time=_STARTED + timedelta(minutes=1),
        raw_suffix=f"{name}-root",
        pid=4242,
        agent_name=name,
        agent_session=name,
        agent_session_role="root",
        agent_clan=clan,
        agent_clan_generation=clan_generation,
    )
    monitor = Agent(
        agent_type=agent_type,
        cl_name=f"{name}--mon",
        project_file=root.project_file,
        status=label,
        status_bucket=monitor_state_bucket(state),
        start_time=_STARTED + timedelta(minutes=1),
        stop_time=_STARTED + timedelta(minutes=2),
        raw_suffix=f"{name}-mon",
        parent_timestamp=root.raw_suffix,
        pid=4343,
        agent_name=f"{name}--mon",
        agent_session=name,
        agent_session_role="monitor",
        role_suffix="--mon",
        agent_clan=clan,
        agent_clan_generation=clan_generation,
        monitor_id=f"m-{name}",
        monitor_state=state,
        monitor_start_status="TESTING",
        monitor_stop_status=label,
    )
    for field, value in monitor_facts.items():
        assert hasattr(monitor, field), field
        setattr(monitor, field, value)
    root.runtime_children = [monitor]
    apply_status_overrides([root, monitor])
    return root, monitor
