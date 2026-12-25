"""Compatibility exports for agent-name lookup helpers.

The implementation is split by responsibility:

* :mod:`_lookup_named` finds exact and historical agent names.
* :mod:`_lookup_groups` aggregates agent sessions and clans.
* :mod:`_lookup_resolution` resolves resume and wait references.
* :mod:`_lookup_workflow` performs the targeted workflow completion scan.

Name lookup consumes the artifact snapshot produced by
:func:`sase.core.agent_scan_facade.scan_agent_artifacts`, while workflow
completion deliberately uses a targeted direct walk for this performance-
sensitive path. Both scan artifacts across all project lifecycle states.
"""

from sase.agent.names._lookup_groups import (
    AgentClan,
    AgentClanMember,
    AgentSession,
    AgentSessionMember,
    find_agent_clan,
    find_agent_session,
    find_agent_session_by_member_artifact_dir,
    find_agent_session_by_root_artifact_dir,
    is_agent_clan_complete,
    is_agent_session_complete,
    most_recent_completed_clan_member,
    most_recent_completed_agent_session_member,
)
from sase.agent.names._lookup_named import (
    find_named_agent,
    find_named_agents,
    get_most_recent_agent_name,
    get_most_recent_agent_ref,
    named_agent_process_alive,
)
from sase.agent.names._lookup_resolution import (
    resolve_resume_agent_name,
    resolve_wait_dependency,
)
from sase.agent.names._lookup_workflow import is_workflow_complete

__all__ = [
    "AgentClan",
    "AgentClanMember",
    "AgentSession",
    "AgentSessionMember",
    "find_agent_clan",
    "find_agent_session",
    "find_agent_session_by_member_artifact_dir",
    "find_agent_session_by_root_artifact_dir",
    "find_named_agent",
    "find_named_agents",
    "get_most_recent_agent_name",
    "get_most_recent_agent_ref",
    "is_agent_clan_complete",
    "is_agent_session_complete",
    "is_workflow_complete",
    "most_recent_completed_clan_member",
    "most_recent_completed_agent_session_member",
    "named_agent_process_alive",
    "resolve_resume_agent_name",
    "resolve_wait_dependency",
]
