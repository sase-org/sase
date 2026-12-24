"""Shared helpers for the ``test_agent_tribe_summary*`` test modules.

Helpers used by more than one of those modules live here under public names so
none of them imports a ``_``-prefixed name from another.
"""

from __future__ import annotations

from datetime import datetime

from sase.ace.tui.models.agent import Agent, AgentType

__all__ = ["NOW", "make_agent"]

NOW = datetime(2026, 7, 18, 15, 0, 0)


def make_agent(
    name: str,
    status: str,
    *,
    start_minute: int,
    clan: str | None = None,
    generation: str | None = None,
    agent_session: str | None = None,
    role: str | None = None,
    parent: str | None = None,
) -> Agent:
    start = datetime(2026, 7, 18, 14, start_minute, 0)
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=name,
        project_file="/tmp/demo.sase",
        status=status,
        start_time=start,
        run_start_time=start,
        stop_time=NOW if status in {"DONE", "FAILED"} else None,
        raw_suffix=f"suffix-{name}",
        agent_name=name,
        agent_clan=clan,
        agent_clan_generation=generation,
        agent_session=agent_session,
        agent_session_role="root" if role == "plan" else role,
        role_suffix=f"--{role}" if role else None,
        plan_chain_root=role == "plan",
        parent_timestamp=parent,
        model="gpt-5",
    )
