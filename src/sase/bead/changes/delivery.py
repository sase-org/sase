"""How far each change to a bead got with the agents that have to read it.

A step says what SASE did. *Read* means SASE displayed the change to the agent,
not that the agent agreed with it. The records are local, so a bead worked on
another machine only ever shows *Saved*.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from sase.bead.changes.render import change_time_label, render_change_lines
from sase.bead.changes.session import (
    OTHER_AGENTS_MUST_READ,
    change_session_id,
    change_session_name,
)
from sase.bead.model import BeadNote, Issue, Status
from sase.core.bead_changes_facade import (
    BeadChange,
    BeadSessionRecord,
    list_session_records,
    query_bead_changes,
)

_logger = logging.getLogger(__name__)

_NOTE_KINDS = frozenset({"note_added", "note_edited"})
_WORKED_STATUSES = frozenset({Status.CLAIMED, Status.IN_PROGRESS})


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
        records = [
            record
            for record in list_session_records(issue.id)
            if record.baseline is not None
        ]
        if not records and issue.status not in _WORKED_STATUSES:
            return BeadDelivery()
        found = query_bead_changes(
            beads_dir, issue.id, other_agents=OTHER_AGENTS_MUST_READ
        )
        names = {
            record.session_id: change_session_name(record.session_id)
            for record in records
        }
        records.sort(key=lambda record: names[record.session_id])
        delivered = (
            (change, _steps(change, records, names)) for change in found.changes
        )
        return BeadDelivery(tuple(item for item in delivered if item[1].labels))
    except Exception as exc:  # noqa: BLE001 - the bead itself still shows.
        _logger.warning(
            "Could not tell how far changes on bead %s got: %s", issue.id, exc
        )
        return BeadDelivery()


def _steps(
    change: BeadChange, records: Sequence[BeadSessionRecord], names: dict[str, str]
) -> DeliverySteps:
    if not records:
        # The agent's own notes look the same from here, so leave out agents.
        return DeliverySteps(("Saved",) if change.origin != "agent" else ())
    named = len(records) > 1
    author = _author_session(change)
    labels = []
    for record in records:
        if record.session_id == author:
            continue
        label = _furthest_step(change.event_id, record)
        if label is not None:
            labels.append(f"{names[record.session_id]}: {label}" if named else label)
    return DeliverySteps(tuple(labels), named)


def _author_session(change: BeadChange) -> str | None:
    if change.origin != "agent":
        return None
    try:
        return change_session_id(change.actor)
    except Exception:  # noqa: BLE001 - an unusable name belongs to nobody.
        return None


def _furthest_step(event_id: str, record: BeadSessionRecord) -> str | None:
    """Return how far one event got, or ``None`` when the agent need not read it."""
    read_at = record.read_at.get(event_id)
    if read_at is not None:
        return f"Read {change_time_label(read_at)}".rstrip()
    if event_id in record.seen:
        return None
    if record.cutoff is not None and event_id not in record.cutoff:
        return "Too late"
    return "Shown" if event_id in record.shown else "Saved"


__all__ = ["BeadDelivery", "DeliverySteps", "load_bead_delivery"]
