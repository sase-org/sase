"""The readers of a bead on this machine and how far a change got with each.

A step says what SASE did. *Read* means SASE displayed the change to the agent,
not that the agent agreed with it. The records are local, so an agent on another
machine is never listed.

Integrations ask here instead of parsing the labels in
:mod:`~sase.bead.changes.delivery`::

    bead_readers(bead_id).deliveries(beads_dir, change_ids)

A change ID is the ID of the bead event that made the change. For a new note
that is the note's own ID.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sase.bead.changes.session import (
    OTHER_AGENTS_MUST_READ,
    change_session_id,
    change_session_name,
    role_must_read,
)
from sase.core.bead_changes_facade import (
    BeadChange,
    BeadSessionRecord,
    BeadSessionRole,
    list_session_records,
    query_bead_changes,
)

DeliveryStep = Literal["saved", "shown", "read", "too_late"]


@dataclass(frozen=True)
class AgentDelivery:
    """The furthest step of one change with one agent that has to read it."""

    agent: str
    """The name this machine shows for the agent."""

    step: DeliveryStep

    read_at: str | None = None
    """When the agent read the change. Set only when *step* is ``read``."""

    role: BeadSessionRole = "owner"
    """The agent's role on this bead."""


@dataclass(frozen=True)
class ChangeDelivery:
    """How far one change to a bead got."""

    change_id: str

    saved: bool
    """Whether this clone of the store has the change."""

    agents: tuple[AgentDelivery, ...] = ()
    """One entry for each agent that has to read the change, by name.

    Empty when nobody has to: no agent tracks the bead yet, the change is one
    agents are not told about, or every agent wrote it or started with it.
    Followers are only told about changes that people make.
    """

    started_with: tuple[str, ...] = ()
    """Agents that started after the change, so the bead they got had it."""


@dataclass(frozen=True)
class BeadFollowers:
    """A snapshot of the agent sessions tracking one bead."""

    bead_id: str

    records: tuple[tuple[str, BeadSessionRecord], ...] = ()
    """Each agent's shown name and record, including its role, sorted by name."""

    def delivery_of(self, change: BeadChange) -> ChangeDelivery:
        """Return how far a change that agents have to read got."""
        author = _author_session(change)
        agents = []
        started_with = []
        for name, record in self.records:
            if record.session_id == author or not role_must_read(record.role, change):
                continue
            delivery = _agent_delivery(name, change.event_id, record)
            if delivery is not None:
                agents.append(delivery)
            elif change.event_id in (record.baseline or ()):
                started_with.append(name)
        return ChangeDelivery(
            change.event_id,
            saved=True,
            agents=tuple(agents),
            started_with=tuple(started_with),
        )

    def deliveries(
        self, beads_dir: Path | str, change_ids: Iterable[str]
    ) -> dict[str, ChangeDelivery]:
        """Return how far each of *change_ids* got, keyed by change ID.

        Raises when the store cannot be read or does not have the bead, so a
        caller never takes a failed look for a change nobody has read.
        """
        found = query_bead_changes(
            beads_dir, self.bead_id, other_agents=OTHER_AGENTS_MUST_READ
        )
        stored = frozenset(found.event_ids)
        must_read = {change.event_id: change for change in found.changes}
        return {
            change_id: (
                self.delivery_of(must_read[change_id])
                if change_id in must_read
                else ChangeDelivery(change_id, saved=change_id in stored)
            )
            for change_id in change_ids
        }


def first_try(name: str, names: Iterable[str]) -> str:
    """Return the agent in *names* that *name* retries, or *name* itself."""
    from sase.agent.names import retry_source_name

    first = source = name
    while (previous := retry_source_name(source)) is not None:
        source = previous
        if source in names:
            first = source
    return first


def bead_readers(bead_id: str) -> BeadFollowers:
    """Return all owners and followers tracking *bead_id* on this machine.

    Includes finished sessions with a starting point. Raises when the records
    cannot be read.
    """
    records = [
        (change_session_name(record.session_id), record)
        for record in list_session_records(bead_id)
        if record.baseline is not None
    ]
    return BeadFollowers(bead_id, tuple(sorted(records, key=lambda item: item[0])))


# symvision: https://github.com/bobs-org/sase-bob.git
def bead_followers(bead_id: str) -> BeadFollowers:
    """Return only owners for older plugins that check whether a bead was read.

    Use :func:`bead_readers` for all tracked agents and their roles.
    """
    readers = bead_readers(bead_id)
    owners = tuple(item for item in readers.records if item[1].role == "owner")
    return BeadFollowers(bead_id, owners)


def _author_session(change: BeadChange) -> str | None:
    if change.origin != "agent":
        return None
    try:
        return change_session_id(change.actor)
    except Exception:  # noqa: BLE001 - an unusable name belongs to nobody.
        return None


def _agent_delivery(
    agent: str, event_id: str, record: BeadSessionRecord
) -> AgentDelivery | None:
    """Return how far one event got, or ``None`` when the agent need not read it."""
    read_at = record.read_at.get(event_id)
    if read_at is not None:
        return AgentDelivery(agent, "read", read_at, role=record.role)
    if event_id in record.seen:
        return None
    if record.cutoff is not None and event_id not in record.cutoff:
        return AgentDelivery(agent, "too_late", role=record.role)
    step: DeliveryStep = "shown" if event_id in record.shown else "saved"
    return AgentDelivery(agent, step, role=record.role)


__all__ = [
    "AgentDelivery",
    "BeadFollowers",
    "ChangeDelivery",
    "DeliveryStep",
    "bead_followers",
    "bead_readers",
    "first_try",
]
