"""Which agents belong to one task bead, judged by recorded facts only.

A task bead can run as one worker named after it or as a swarm, and the swarm's
clan can carry the same name. A launch that changes the shape may replace a
whole session or clan, so a shared name is not enough: every group of agents
has to say that it was launched for exactly this bead.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from sase.bead._cli_work_cleanup_targets_views import (
    AgentOwnerView,
    normalized_path_key,
    record_agent_name,
)

if TYPE_CHECKING:
    from sase.bead.cli_work_cleanup_types import TaskLaunch
    from sase.core.agent_scan_wire import AgentArtifactRecordWire

type TaskOwnership = Literal["owned", "foreign", "unknown"]


@dataclass(frozen=True)
class ClanGeneration:
    """One generation of a clan, with every turn of its members."""

    clan: str
    generation: str
    records: tuple[AgentArtifactRecordWire, ...]
    #: Sessions and one-turn members, as other agents and beads name them.
    member_names: frozenset[str]


def record_task_ownership(
    record: AgentArtifactRecordWire, task_id: str
) -> TaskOwnership:
    """Return whether *record* was launched for exactly *task_id*.

    Every swarm member records its launch bead. Older records have only the
    bead they were assigned to, which one member of a swarm has.
    """
    meta = record.agent_meta
    if meta is None:
        return "unknown"
    if meta.launch_bead_id:
        return "owned" if meta.launch_bead_id == task_id else "foreign"
    assigned = meta.bead_id or meta.phase_bead_id or meta.epic_bead_id
    if not assigned:
        return "unknown"
    return "owned" if assigned == task_id else "foreign"


def group_task_ownership(
    records: Iterable[AgentArtifactRecordWire], task_id: str
) -> TaskOwnership:
    """Return the ownership of one session or clan generation as a whole.

    A member without evidence belongs with the others. One that was launched
    for another bead makes the group someone else's.
    """
    seen = {record_task_ownership(record, task_id) for record in records}
    if "foreign" in seen:
        return "foreign"
    return "owned" if "owned" in seen else "unknown"


def worker_records(
    view: AgentOwnerView, name: str
) -> tuple[AgentArtifactRecordWire, ...]:
    """Return every turn of the agent *name*, whether or not it is a session."""
    return _distinct(
        (
            *view.records_for_agent_name(name),
            *view.agent_session_members_by_key.get(_name_key(view, name), ()),
        )
    )


def clan_generations(view: AgentOwnerView, clan: str) -> tuple[ClanGeneration, ...]:
    """Return each generation of *clan*, matched exactly and oldest first.

    A follow-up turn that a session created in-process may not repeat its clan,
    so the other turns of a member's session count too. The agents of an epic
    named below the clan record their own clan and never appear.
    """
    by_generation: dict[str, list[AgentArtifactRecordWire]] = {}
    for record in view.clan_members_by_key.get(_name_key(view, clan), ()):
        by_generation.setdefault(_clan_generation(record), []).append(record)
    return tuple(
        _clan_generation_group(view, clan, generation, records)
        for generation, records in sorted(by_generation.items())
    )


def _clan_generation_group(
    view: AgentOwnerView,
    clan: str,
    generation: str,
    records: list[AgentArtifactRecordWire],
) -> ClanGeneration:
    names: set[str] = set()
    turns = list(records)
    for record in records:
        meta = record.agent_meta
        session = None if meta is None else meta.agent_session
        name = session or record_agent_name(record)
        if name:
            names.add(name)
        if not session:
            continue
        turns.extend(
            turn
            for turn in view.agent_session_members_by_key.get(
                _name_key(view, session), ()
            )
            if turn.agent_meta is not None and not turn.agent_meta.agent_clan
        )
    return ClanGeneration(clan, generation, _distinct(turns), frozenset(names))


def is_task_clan_generation(
    records: Iterable[AgentArtifactRecordWire], task: TaskLaunch, *, generation: object
) -> bool:
    """Whether *records* are all members of the task's own clan *generation*."""
    members = tuple(records)
    return group_task_ownership(members, task.task_id) == "owned" and all(
        record.agent_meta is not None
        and record.agent_meta.agent_clan == task.clan
        and record.agent_meta.agent_clan_generation == generation
        for record in members
    )


def task_clan_names(view: AgentOwnerView, task_id: str) -> tuple[str, ...]:
    """Return the clans that have a member launched for exactly *task_id*."""
    names: dict[str, str] = {}
    for record in view.records_by_artifact_dir.values():
        meta = record.agent_meta
        if (
            meta is not None
            and meta.agent_clan
            and record_task_ownership(record, task_id) == "owned"
        ):
            names.setdefault(_name_key(view, meta.agent_clan), meta.agent_clan)
    return tuple(names[key] for key in sorted(names))


def ownership_evidence(record: AgentArtifactRecordWire) -> str:
    """Return the facts that tie *record* to its task, for a later comparison.

    A wipe is allowed only while these are what they were when it was approved.
    """
    meta = record.agent_meta
    if meta is None:
        return "none"
    facts = (
        meta.name,
        meta.agent_session,
        meta.agent_clan,
        meta.agent_clan_generation,
        meta.launch_bead_id,
        meta.bead_id,
    )
    return "\x1f".join(fact or "" for fact in facts)


def same_agent_name(view: AgentOwnerView, left: str, right: str) -> bool:
    return _name_key(view, left) == _name_key(view, right)


def _clan_generation(record: AgentArtifactRecordWire) -> str:
    meta = record.agent_meta
    return (None if meta is None else meta.agent_clan_generation) or ""


def _name_key(view: AgentOwnerView, name: str) -> str:
    from sase.core.agent_identity_facade import current_owner_agent_name_key

    return current_owner_agent_name_key(name, view.identity)


def _distinct(
    records: Iterable[AgentArtifactRecordWire],
) -> tuple[AgentArtifactRecordWire, ...]:
    by_dir = {normalized_path_key(record.artifact_dir): record for record in records}
    return tuple(by_dir[key] for key in sorted(by_dir))


__all__ = [
    "ClanGeneration",
    "TaskOwnership",
    "clan_generations",
    "group_task_ownership",
    "is_task_clan_generation",
    "ownership_evidence",
    "record_task_ownership",
    "same_agent_name",
    "task_clan_names",
    "worker_records",
]
