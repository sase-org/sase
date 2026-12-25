"""The labels that show a person how far each change to a bead got.

:mod:`~sase.bead.changes.followers` decides the steps and says what each means.
Its records are local, so a bead worked on another machine only ever shows
*Saved*.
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
    bead_followers,
)
from sase.bead.changes.render import change_time_label, render_change_lines
from sase.bead.changes.session import OTHER_AGENTS_MUST_READ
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
    """The furthest step of one change, for each agent that has to read it."""

    labels: tuple[str, ...] = ()

    named: bool = False
    """Whether each label names its agent, because several follow the bead."""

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
        followers = bead_followers(issue.id)
        if not followers.records and issue.status not in _WORKED_STATUSES:
            return BeadDelivery()
        found = query_bead_changes(
            beads_dir, issue.id, other_agents=OTHER_AGENTS_MUST_READ
        )
        delivered = ((change, _steps(change, followers)) for change in found.changes)
        return BeadDelivery(tuple(item for item in delivered if item[1].labels))
    except Exception as exc:  # noqa: BLE001 - the bead itself still shows.
        _logger.warning(
            "Could not tell how far changes on bead %s got: %s", issue.id, exc
        )
        return BeadDelivery()


def _steps(change: BeadChange, followers: BeadFollowers) -> DeliverySteps:
    if not followers.records:
        # The agent's own notes look the same from here, so leave out agents.
        return DeliverySteps(("Saved",) if change.origin != "agent" else ())
    named = len(followers.records) > 1
    return DeliverySteps(_labels(followers.delivery_of(change), named), named)


def _labels(delivery: ChangeDelivery, named: bool) -> tuple[str, ...]:
    return tuple(
        f"{agent.agent}: {_label(agent)}" if named else _label(agent)
        for agent in delivery.agents
    )


def _label(delivery: AgentDelivery) -> str:
    label = _STEP_LABELS[delivery.step]
    if delivery.read_at is None:
        return label
    return f"{label} {change_time_label(delivery.read_at)}".rstrip()


__all__ = ["BeadDelivery", "DeliverySteps", "load_bead_delivery"]
