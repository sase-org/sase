"""Stable plugin API for host-owned agent completion facts."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sase.agent._host_completion_history import query_history_records
from sase.agent._host_completion_research import (
    clan_history_filter,
    lookup_research_clan,
    lookup_research_report,
    research_clan_status,
)
from sase.agent._host_completion_task_swarm import (
    lookup_task_swarm,
    task_swarm_status,
)
from sase.agent._host_completion_types import (
    HostCompletion,
    Recovery as Recovery,
    ResearchClanStatus,
    ResearchReportRecord,
    TaskSwarmMember as TaskSwarmMember,
    TaskSwarmStatus,
    Verdict,
    unknown_completion,
)
from sase.agent._host_completion_verdict import verdict_from_records
from sase.agent.names import (
    NamedAgent,
    find_named_agent,
    find_named_agents,
    named_agent_process_alive,
)
from sase.agent.names._lookup_artifacts import projects_root
from sase.core.agent_scan_facade import scan_agent_artifact_dirs
from sase.plan_chain import agent_session_base


@dataclass(frozen=True, slots=True)
class _AgentObservation:
    """One name in a :class:`_HostObservation`.

    ``alive`` is the state of the agent's process at the moment its name was read.
    ``unavailable`` means the name lookup could prove neither a hit nor a miss.
    """

    agent: NamedAgent | None = None
    alive: bool = False
    completion: HostCompletion | None = None
    unavailable: bool = False


@dataclass(frozen=True, slots=True)
class _HostObservation:
    """What one index read says about every agent, clan and swarm asked for."""

    agents: dict[str, _AgentObservation] = field(default_factory=dict)
    clans: dict[str, ResearchClanStatus | None] = field(default_factory=dict)
    swarms: dict[str, TaskSwarmStatus | None] = field(default_factory=dict)


# symvision: https://github.com/bobs-org/sase-bob.git
def lookup(name: str) -> HostCompletion | None:
    """Return the host verdict for *name*, or ``None`` when it is not present.

    The artifact index provides the full session history. If the name lookup,
    history query, or any relevant artifact record is unreadable or
    incomplete, return an ``unknown`` verdict. In particular, an incomplete
    session history can never produce an optimistic ``settled`` result.
    """

    if not isinstance(name, str) or not name.strip():
        return None
    try:
        named = find_named_agent(name.strip(), include_dead=True)
    except Exception:  # noqa: BLE001 - this public API degrades to unknown.
        return unknown_completion()
    if named is None:
        return None
    session = _session_of(named)
    if session is None:
        return unknown_completion()
    return _session_completion(
        session, query_history_records([_session_filter(session)])
    )


# symvision: https://github.com/bobs-org/sase-bob.git
def observe(
    names: Iterable[str] = (),
    *,
    clans: Iterable[str] = (),
    swarms: Iterable[str] = (),
) -> _HostObservation:
    """Look up many agents, research clans and task swarms with one index read.

    A full-history index query costs about the same for one session as for twenty, so a
    plugin that follows many agents asks for all of them here. Every entry equals what
    :func:`lookup`, :func:`lookup_research_clan` or :func:`lookup_task_swarm` returns
    for that name alone; *swarms* takes bead IDs. When the shared read is incomplete,
    each of them is read by itself, so that one unreadable record never hides the others.
    """
    agents = _named_agents(_unique_names(names))
    # Before the slow history read, so that it matches each agent's ``is_done``.
    alive = {
        name
        for name, (named, _proven) in agents.items()
        if named is not None and named_agent_process_alive(named)
    }
    sessions = {
        name: None if named is None else _session_of(named)
        for name, (named, _proven) in agents.items()
    }
    session_filters = {
        name: _session_filter(session)
        for name, session in sessions.items()
        if session is not None
    }
    clan_filters = {clan: clan_history_filter(clan) for clan in _unique_names(clans)}
    # A swarm's members are named under its bead, as a clan's are under the clan.
    swarm_filters = {bead: clan_history_filter(bead) for bead in _unique_names(swarms)}
    filters = [
        *session_filters.values(),
        *clan_filters.values(),
        *swarm_filters.values(),
    ]
    shared = query_history_records(filters) if filters else []

    def records_for(wanted: Mapping[str, Any]) -> list[Any] | None:
        if shared is not None or len(filters) == 1:
            return shared
        return query_history_records([wanted])

    observed: dict[str, _AgentObservation] = {}
    for name, (named, proven) in agents.items():
        session = sessions[name]
        completion: HostCompletion | None = None
        if session is not None:
            completion = _session_completion(
                session, records_for(session_filters[name])
            )
        elif named is not None or not proven:
            completion = unknown_completion()
        observed[name] = _AgentObservation(
            agent=named,
            alive=name in alive,
            completion=completion,
            unavailable=not proven,
        )
    return _HostObservation(
        agents=observed,
        clans={
            clan: research_clan_status(clan, records_for(wanted))
            for clan, wanted in clan_filters.items()
        },
        swarms={
            bead: task_swarm_status(bead, records_for(wanted))
            for bead, wanted in swarm_filters.items()
        },
    )


def _unique_names(names: Iterable[str]) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            name.strip() for name in names if isinstance(name, str) and name.strip()
        )
    )


def _named_agents(names: Sequence[str]) -> dict[str, tuple[NamedAgent | None, bool]]:
    """Each name's agent, and whether the lookup proved that answer."""
    try:
        return {
            name: (named, True)
            for name, named in find_named_agents(names, include_dead=True).items()
        }
    except Exception:  # noqa: BLE001 - one unprovable name must not hide the others.
        pass
    found: dict[str, tuple[NamedAgent | None, bool]] = {}
    for name in names:
        try:
            found[name] = (find_named_agent(name, include_dead=True), True)
        except Exception:  # noqa: BLE001 - this public API degrades to unknown.
            found[name] = (None, False)
    return found


@dataclass(frozen=True, slots=True)
class _Session:
    """One named agent's own artifact record and the session it belongs to."""

    root: Any
    name: str


def _session_of(named: NamedAgent) -> _Session | None:
    """The session of *named*, or ``None`` when its own record is unreadable."""
    try:
        root_scan = scan_agent_artifact_dirs(projects_root(), [named.artifacts_dir])
    except Exception:  # noqa: BLE001 - unreadable host records are unknown.
        return None
    if (
        root_scan.stats.json_decode_errors
        or root_scan.stats.os_errors
        or len(root_scan.records) != 1
    ):
        return None

    root_record = root_scan.records[0]
    meta = root_record.agent_meta
    if meta is None:
        return None
    session_name = (
        meta.agent_session
        or (
            agent_session_base(meta.name, agent_clan=meta.agent_clan)
            if meta.name
            else None
        )
        or meta.name
        or named.name
    )
    return _Session(root=root_record, name=session_name)


def _session_filter(session: _Session) -> dict[str, Any]:
    return {
        "kind": "all",
        "filters": [
            {
                "kind": "equals",
                "field": "project",
                "value": session.root.project_name,
            },
            {
                "kind": "any",
                "filters": [
                    {"kind": "equals", "field": "agent_name", "value": session.name},
                    {"kind": "equals", "field": "agent_session", "value": session.name},
                    {"kind": "contains", "field": "agent_name", "value": session.name},
                ],
            },
        ],
    }


def _session_completion(
    session: _Session, candidates: Sequence[Any] | None
) -> HostCompletion:
    """The verdict of *session*, from records that may include other sessions'."""
    if candidates is None:
        return unknown_completion()
    project = session.root.project_name
    records = [
        record
        for record in candidates
        if record.agent_meta is not None
        and record.project_name == project
        and (
            record.agent_meta.name == session.name
            or record.agent_meta.agent_session == session.name
            or (
                record.agent_meta.name is not None
                and agent_session_base(
                    record.agent_meta.name,
                    agent_clan=record.agent_meta.agent_clan,
                )
                == session.name
            )
        )
    ]
    if not any(record.artifact_dir == session.root.artifact_dir for record in records):
        records.append(session.root)
    return verdict_from_records(records, recovery_project=project)


__all__ = [
    "HostCompletion",
    "ResearchClanStatus",
    "ResearchReportRecord",
    "TaskSwarmStatus",
    "Verdict",
    "lookup",
    "lookup_research_clan",
    "lookup_research_report",
    "lookup_task_swarm",
]
