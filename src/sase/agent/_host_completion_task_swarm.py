"""Who owns a bead's task swarm, and how each member stands.

A task swarm has no fixed roles, so nothing here reads a name's suffix to find the
owner. Every member recorded ``launch_bead_id`` and ``swarm_owner`` when it was
launched (:mod:`sase.agent.launch_bead`). A declared swarm such as
``#research_swarm`` records no owner and is not a task swarm.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sase.agent._host_completion_history import query_history_records
from sase.agent._host_completion_research import (
    clan_history_filter,
    clan_member_session_name,
)
from sase.agent._host_completion_types import TaskSwarmMember, TaskSwarmStatus
from sase.agent._host_completion_verdict import verdict_from_records
from sase.agent.launch_bead import SWARM_OWNER_FIELD
from sase.agent.names import retry_source_name
from sase.axe.agent_meta import read_live_agent_meta


def lookup_task_swarm(bead_id: str) -> TaskSwarmStatus | None:
    """Return the swarm launched for *bead_id*, or ``None`` when there is none.

    Fails closed: see :class:`TaskSwarmStatus` for what an unreadable one looks like.
    """
    if not isinstance(bead_id, str) or not bead_id.strip():
        return None
    bead = bead_id.strip()
    return task_swarm_status(bead, query_history_records([clan_history_filter(bead)]))


def task_swarm_status(
    bead_id: str, candidates: Sequence[Any] | None
) -> TaskSwarmStatus | None:
    """The state of one swarm, from records that may include other agents'."""
    if candidates is None:
        return TaskSwarmStatus(bead_id)
    prefix = f"{bead_id}."
    sessions: dict[str, list[Any]] = {}
    for record in candidates:
        if record.agent_meta is None:
            continue
        session = clan_member_session_name(record.agent_meta, clan_name=bead_id)
        if session is not None and session.startswith(prefix):
            sessions.setdefault(session, []).append(record)

    owners: set[str] = set()
    runs: dict[str, list[tuple[str, list[Any]]]] = {}
    for session, records in sessions.items():
        owner = _recorded_owner(bead_id, records)
        if owner is None:
            continue
        owners.add(owner)
        member = _planned_name(session, prefix)
        runs.setdefault(member, []).append((session, records))
    if not owners:
        return None
    if len(owners) > 1:
        return TaskSwarmStatus(bead_id)

    members: dict[str, TaskSwarmMember] = {}
    for member, found in sorted(runs.items()):
        agent_name, records = max(found, key=lambda run: _newest(run[1]))
        members[member] = TaskSwarmMember(
            name=member,
            agent_name=agent_name,
            completion=verdict_from_records(
                records, recovery_project=str(records[0].project_name)
            ),
        )
    return TaskSwarmStatus(bead_id, owner_name=owners.pop(), members=members)


def _recorded_owner(bead_id: str, records: Sequence[Any]) -> str | None:
    """The owner that a session's turns name, newest first.

    A monitor turn copies neither field, and an agent of an epic below the bead was
    launched for a bead of its own.
    """
    for record in sorted(records, key=_order, reverse=True):
        if record.agent_meta.launch_bead_id != bead_id:
            continue
        owner = read_live_agent_meta(record.artifact_dir).get(SWARM_OWNER_FIELD)
        if isinstance(owner, str) and owner.strip():
            return owner.strip()
    return None


def _planned_name(session: str, prefix: str) -> str:
    """The member that *session* is, or that it is a retry of.

    ``<bead>.r1`` is a step called ``r1``, because the bead itself is no member.
    """
    source = retry_source_name(session)
    while source is not None and source.startswith(prefix):
        session, source = source, retry_source_name(source)
    return session


def _newest(records: Sequence[Any]) -> tuple[str, str]:
    return max(_order(record) for record in records)


def _order(record: Any) -> tuple[str, str]:
    return str(record.timestamp), str(record.artifact_dir)


__all__ = ["lookup_task_swarm", "task_swarm_status"]
