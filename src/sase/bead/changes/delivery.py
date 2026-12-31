"""The labels that show a person how far each change to a bead got.

:mod:`~sase.bead.changes.followers` decides the steps and says what each means.
Its records are local, so a bead worked on another machine only ever shows
*Saved*.

On a bead with followers, each change gets one label: the owner's step, then
how many followers have read it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from sase.bead.changes.followers import (
    AgentDelivery,
    BeadFollowers,
    ChangeDelivery,
    DeliveryStep,
    bead_readers,
    first_try,
)
from sase.bead.changes.render import change_time_label, render_change_lines
from sase.bead.changes.session import (
    OTHER_AGENTS_MUST_READ,
    change_session_id,
    change_session_name,
)
from sase.bead.model import BeadNote, Issue, Status
from sase.core.bead_changes_facade import BeadChange, query_bead_changes

_logger = logging.getLogger(__name__)

_NOTE_KINDS = frozenset({"note_added", "note_edited"})
_WORKED_STATUSES = frozenset({Status.CLAIMED, Status.IN_PROGRESS})
_STEP_LABELS: dict[DeliveryStep, str] = {
    "saved": "Saved",
    "shown": "Shown",
    "read": "Read",
    "too_late": "Too late",
}


@dataclass(frozen=True)
class DeliverySteps:
    """The furthest step of one change, for the agents that have to read it."""

    labels: tuple[str, ...] = ()

    named: bool = False
    """Whether each label names its agent, because several of them own the bead."""

    @property
    def suffix(self) -> str:
        """What to append to the change's own line."""
        return f" · {self.labels[0]}" if self.labels and not self.named else ""

    @property
    def lines(self) -> tuple[str, ...]:
        """One line per agent, to put below the change's own line."""
        return self.labels if self.named else ()


@dataclass(frozen=True)
class BeadDelivery:
    """The delivery steps of every change some agent has to read."""

    changes: tuple[tuple[BeadChange, DeliverySteps], ...] = ()

    def note_steps(self, note: BeadNote) -> DeliverySteps:
        """Return the steps of the note's latest edit, else of the note itself."""
        found = DeliverySteps()
        for change, steps in self.changes:
            if change.kind == "note_added" and change.event_id == note.id:
                found = steps
            elif change.kind == "note_edited" and change.timestamp == note.edited_at:
                return steps
        return found

    def edits(self) -> list[tuple[str, DeliverySteps]]:
        """Return a summary line and the steps of each change no note shows."""
        found = [item for item in self.changes if item[0].kind not in _NOTE_KINDS]
        summaries = render_change_lines([change for change, _ in found], indent="")
        return [
            (summary, steps)
            for summary, (_, steps) in zip(summaries, found, strict=True)
        ]


def load_bead_delivery(beads_dir: Path | str, issue: Issue) -> BeadDelivery:
    """Return how far each change to *issue* got.

    Changes from before an agent started, and its own, need no delivery. When no
    agent on this machine follows the bead but it is being worked on, a person's
    changes are *Saved*. An unreadable store or record shows nothing.
    """
    try:
        readers = bead_readers(issue.id)
        if not readers.records and issue.status not in _WORKED_STATUSES:
            return BeadDelivery()
        found = query_bead_changes(
            beads_dir, issue.id, other_agents=OTHER_AGENTS_MUST_READ
        )
        swarm = _swarm(issue, readers)
        delivered = (
            (change, _steps(change, readers, swarm)) for change in found.changes
        )
        return BeadDelivery(tuple(item for item in delivered if item[1].labels))
    except Exception as exc:  # noqa: BLE001 - the bead itself still shows.
        _logger.warning(
            "Could not tell how far changes on bead %s got: %s", issue.id, exc
        )
        return BeadDelivery()


@dataclass(frozen=True)
class _Swarm:
    """Who owns and who follows a bead that has followers."""

    assignee: str
    """The assigned agent, or an empty string when this machine has no record."""

    followers: tuple[tuple[str, ...], ...]
    """The tries of each follower, the latest last."""


def _swarm(issue: Issue, readers: BeadFollowers) -> _Swarm | None:
    """Return the owner and followers, or ``None`` when nobody follows the bead."""
    records = dict(readers.records)
    if all(record.role == "owner" for record in records.values()):
        return None
    roots = {name: first_try(name, records) for name in records}
    owners = {roots[name] for name, record in records.items() if record.role == "owner"}
    tries: dict[str, list[str]] = {}
    # A retry's name is longer than the name it was made from.
    for name in sorted(records, key=lambda item: (len(item), item)):
        if roots[name] not in owners:
            tries.setdefault(roots[name], []).append(name)
    assignee = issue.assignee.strip()
    if assignee and "@" not in assignee:
        assignee = change_session_name(change_session_id(assignee))
    return _Swarm(
        assignee if assignee in records else "",
        tuple(tuple(names) for names in tries.values()),
    )


def _steps(
    change: BeadChange, readers: BeadFollowers, swarm: _Swarm | None
) -> DeliverySteps:
    if not readers.records:
        # The agent's own notes look the same from here, so leave out agents.
        return DeliverySteps(("Saved",) if change.origin != "agent" else ())
    delivery = readers.delivery_of(change)
    if swarm is not None:
        return _swarm_steps(delivery, swarm)
    named = len(readers.records) > 1
    return DeliverySteps(_labels(delivery.agents, named), named)


def _swarm_steps(delivery: ChangeDelivery, swarm: _Swarm) -> DeliverySteps:
    """Return the owner's step and one count for all followers, as one label."""
    owners = tuple(
        agent
        for agent in delivery.agents
        if agent.role == "owner" and swarm.assignee in {"", agent.agent}
    )
    named = len(owners) > 1
    found = {agent.agent: agent.step for agent in delivery.agents}
    steps = [found[tries[-1]] for tries in swarm.followers if tries[-1] in found]
    if not steps:
        return DeliverySteps(_labels(owners, named), named)
    noun = "follower" if len(steps) == 1 else "followers"
    counts = [f"Read by {steps.count('read')} of {len(steps)} {noun}"]
    if late := steps.count("too_late"):
        counts.append(f"{late} finished before it")
    return DeliverySteps((" · ".join((*_labels(owners, named), *counts)),))


def _labels(agents: tuple[AgentDelivery, ...], named: bool) -> tuple[str, ...]:
    return tuple(
        f"{agent.agent}: {_label(agent)}" if named else _label(agent)
        for agent in agents
    )


def _label(delivery: AgentDelivery) -> str:
    label = _STEP_LABELS[delivery.step]
    if delivery.read_at is None:
        return label
    return f"{label} {change_time_label(delivery.read_at)}".rstrip()


__all__ = ["BeadDelivery", "DeliverySteps", "load_bead_delivery"]
