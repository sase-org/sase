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
    member_names: frozenset[str] = frozenset()


def record_task_ownership(
    record: AgentArtifactRecordWire, task_id: str
) -> TaskOwnership:
    """Return whether *record* was launched for exactly *task_id*.

    Every swarm member records its launch bead. Older records have only the
    bead they were assigned to, which one member of a swarm has. When a record
    has both, they must agree: one that was launched for the task but works on a
    bead below it is not the task's to replace.
    """
    meta = record.agent_meta
    if meta is None:
        return "unknown"
    assigned = meta.bead_id or meta.phase_bead_id or meta.epic_bead_id
    named = {bead for bead in (meta.launch_bead_id, assigned) if bead}
    if not named:
        return "unknown"
    return "owned" if named == {task_id} else "foreign"


def group_task_ownership(
    records: Iterable[AgentArtifactRecordWire], task_id: str
) -> TaskOwnership:
    """Return the ownership of a group that is known to have run together.

    That is one session, or one recorded clan generation. A member without
    evidence belongs with the others. One that was launched for another bead
    makes the group someone else's.
    """
    seen = {record_task_ownership(record, task_id) for record in records}
    if "foreign" in seen:
        return "foreign"
    return "owned" if "owned" in seen else "unknown"


def generation_ownership(group: ClanGeneration, task_id: str) -> TaskOwnership:
    """Return the ownership of one clan generation as a whole.

    Without a recorded generation nothing says that its members ran together, so
    no member can vouch for another: each has to prove its own ownership.
    """
    if group.generation:
        return group_task_ownership(group.records, task_id)
    by_member: dict[str, list[AgentArtifactRecordWire]] = {}
    for record in group.records:
        by_member.setdefault(member_name(record) or record.artifact_dir, []).append(
            record
        )
    seen = {group_task_ownership(turns, task_id) for turns in by_member.values()}
    if "foreign" in seen:
        return "foreign"
    return "unknown" if "unknown" in seen or not seen else "owned"


def agent_task_ownership(
    view: AgentOwnerView, records: Iterable[AgentArtifactRecordWire], task_id: str
) -> TaskOwnership:
    """Return the ownership of one agent, judged by all of its turns.

    An agent that names no bead itself is the task's when its recorded clan
    generation is.
    """
    turns = tuple(records)
    own = group_task_ownership(turns, task_id)
    if own != "unknown":
        return own
    seen = {
        generation_ownership(group, task_id)
        for group in _generations_of(view, turns)
        if group.generation
    }
    if "foreign" in seen:
        return "foreign"
    return "owned" if seen == {"owned"} else "unknown"


def _generations_of(
    view: AgentOwnerView, records: Iterable[AgentArtifactRecordWire]
) -> tuple[ClanGeneration, ...]:
    """Return every clan generation that has one of *records* in it."""
    turns = tuple(records)
    dirs = {normalized_path_key(record.artifact_dir) for record in turns}
    clans = {
        _name_key(view, record.agent_meta.agent_clan): record.agent_meta.agent_clan
        for record in turns
        if record.agent_meta is not None and record.agent_meta.agent_clan
    }
    return tuple(
        group
        for clan in clans.values()
        for group in clan_generations(view, clan)
        if not dirs.isdisjoint(
            normalized_path_key(record.artifact_dir) for record in group.records
        )
    )


def agent_records(
    view: AgentOwnerView, record: AgentArtifactRecordWire
) -> tuple[AgentArtifactRecordWire, ...]:
    """Return *record* with the other turns of its session."""
    session = None if record.agent_meta is None else record.agent_meta.agent_session
    if not session:
        return (record,)
    return _distinct((record, *worker_records(view, session)))


def vouching_records(
    view: AgentOwnerView, record: AgentArtifactRecordWire, task_id: str
) -> tuple[AgentArtifactRecordWire, ...]:
    """Return the records that the ownership of *record* rests on.

    That is the record itself when it names the task, and otherwise also what
    its session and its clan generation say.
    """
    if record_task_ownership(record, task_id) == "owned":
        return (record,)
    turns = agent_records(view, record)
    return _distinct(
        (
            *turns,
            *(mate for group in _generations_of(view, turns) for mate in group.records),
        )
    )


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
        session = None if record.agent_meta is None else record.agent_meta.agent_session
        name = member_name(record)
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
    group = ClanGeneration(
        task.clan, generation if isinstance(generation, str) else "", members
    )
    return generation_ownership(group, task.task_id) == "owned" and all(
        record.agent_meta is not None
        and record.agent_meta.agent_clan == task.clan
        and record.agent_meta.agent_clan_generation == generation
        for record in members
    )


def targeted_task_ownership(
    record: AgentArtifactRecordWire,
    scanned: Iterable[AgentArtifactRecordWire],
    task_id: str,
) -> TaskOwnership:
    """Return the ownership of *record* when only *scanned* was read.

    A mate from the same recorded clan generation can vouch for it, as in
    :func:`agent_task_ownership`.
    """
    own = record_task_ownership(record, task_id)
    meta = record.agent_meta
    if own != "unknown" or meta is None or not _clan_generation(record):
        return own
    return group_task_ownership(
        (
            mate
            for mate in scanned
            if mate.agent_meta is not None
            and mate.agent_meta.agent_clan == meta.agent_clan
            and _clan_generation(mate) == _clan_generation(record)
        ),
        task_id,
    )


def task_records(
    view: AgentOwnerView, task_id: str
) -> tuple[AgentArtifactRecordWire, ...]:
    """Return every turn that says itself that it was launched for *task_id*."""
    return _distinct(
        record
        for record in view.records_by_artifact_dir.values()
        if record_task_ownership(record, task_id) == "owned"
    )


def task_clan_names(view: AgentOwnerView, task_id: str) -> tuple[str, ...]:
    """Return the clans that have a member launched for exactly *task_id*."""
    names: dict[str, str] = {}
    for record in task_records(view, task_id):
        meta = record.agent_meta
        if meta is not None and meta.agent_clan:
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
        meta.phase_bead_id,
        meta.epic_bead_id,
    )
    return "\x1f".join(fact or "" for fact in facts)


def same_agent_name(view: AgentOwnerView, left: str, right: str) -> bool:
    return _name_key(view, left) == _name_key(view, right)


def retries_agent(view: AgentOwnerView, name: str, source: str) -> bool:
    """Whether *name* was made for a retry of *source*, or for a retry of one.

    Only the retry suffix counts. ``<task>.1.2`` lies under the task's name too,
    but it is an agent of the epic below the task.
    """
    from sase.agent.names import retry_source_name

    previous = retry_source_name(name)
    while previous is not None:
        if same_agent_name(view, previous, source):
            return True
        previous = retry_source_name(previous)
    return False


def member_name(record: AgentArtifactRecordWire) -> str | None:
    """Return the session of a turn, and otherwise the agent's own name."""
    meta = record.agent_meta
    return (None if meta is None else meta.agent_session) or record_agent_name(record)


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
    "agent_records",
    "agent_task_ownership",
    "clan_generations",
    "generation_ownership",
    "group_task_ownership",
    "is_task_clan_generation",
    "member_name",
    "ownership_evidence",
    "record_task_ownership",
    "retries_agent",
    "same_agent_name",
    "targeted_task_ownership",
    "task_clan_names",
    "task_records",
    "vouching_records",
    "worker_records",
]
