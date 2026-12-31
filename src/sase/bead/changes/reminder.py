"""The notice that an agent session has bead changes it has not read.

It compares the two ledger files and never opens the bead store, so it can name
a change the agent's own clone has yet to fetch. ``sase.main.bead_change_reminder``
decides after each command whether this module is worth loading.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sase.bead.changes.render import render_change_notice, render_short_change_notice
from sase.bead.changes.session import role_must_read
from sase.core.bead_changes_facade import (
    BeadChange,
    BeadSessionRole,
    read_change_signal,
    read_session_record,
    update_session_record,
)

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BeadChangeReminder:
    """The changes one session still has to read on its bead."""

    session_id: str
    bead_id: str
    changes: tuple[BeadChange, ...]
    repeated: bool
    """Whether an earlier reminder already listed every one of the changes."""

    role: BeadSessionRole = "owner"

    @property
    def notice(self) -> str:
        """Every change, and the command that reads them."""
        return "\n".join(
            render_change_notice(self.bead_id, self.changes, role=self.role)
        )

    @property
    def text(self) -> str:
        """The full notice the first time, then one line until the bead is read."""
        if self.repeated:
            return render_short_change_notice(
                self.bead_id, self.changes, role=self.role
            )
        return self.notice

    def mark_shown(self) -> None:
        """Record that the agent was shown the full notice."""
        if self.repeated:
            return
        try:
            update_session_record(
                self.session_id,
                self.bead_id,
                shown_event_ids=[change.event_id for change in self.changes],
            )
        except Exception as exc:  # noqa: BLE001 - it is only shown in full again.
            _logger.warning(
                "Could not record the reminder for bead %s: %s", self.bead_id, exc
            )


def pending_change_reminder(
    session_id: str, bead_id: str, *, role: BeadSessionRole = "owner"
) -> BeadChangeReminder | None:
    """Return the reminder *session_id* is due for *bead_id*, if any.

    *role* is what the session is to the bead now. It decides which changes
    count.
    """
    record = read_session_record(session_id, bead_id)
    if record is None or record.baseline is None:
        # Without a starting point there is nothing to compare with.
        return None
    seen = record.seen
    changes = tuple(
        change
        for change in read_change_signal(bead_id)
        if change.event_id not in seen and role_must_read(role, change)
    )
    if not changes:
        return None
    return BeadChangeReminder(
        session_id=session_id,
        bead_id=bead_id,
        changes=changes,
        repeated=all(change.event_id in record.shown for change in changes),
        role=role,
    )


__all__ = ["BeadChangeReminder", "pending_change_reminder"]
