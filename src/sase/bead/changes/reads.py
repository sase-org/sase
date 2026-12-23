"""Track which changes one ``sase bead read`` showed the assigned agent.

The order matters. The set of events is taken before the bead is rendered, so
an event that lands in between stays unread even if the text already shows it.
It is saved only after the output was written, so a failed read clears nothing.
"""

from __future__ import annotations

import logging
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from sase.bead.changes.render import render_change_lines
from sase.bead.changes.session import (
    BeadChangeSession,
    current_change_session,
    owning_beads_dir,
    session_bead_changes,
)
from sase.core.bead_changes_facade import (
    BeadChange,
    BeadChanges,
    BeadSessionRecord,
    read_change_signal,
)

if TYPE_CHECKING:
    from sase.bead._cli_show_batch_shared import ShowBatch

_logger = logging.getLogger(__name__)

#: Longest a read waits to fetch a change another clone has already published.
_REFRESH_LIMIT_SECONDS = 30.0


@dataclass(frozen=True)
class _BeadChangeRead:
    """One read of the session's own bead, before its output is written."""

    session: BeadChangeSession
    beads_dir: Path
    snapshot: BeadChanges
    record: BeadSessionRecord | None
    missing: tuple[BeadChange, ...]
    """Published changes this clone still lacks. They stay unread."""

    @property
    def bead_id(self) -> str:
        return self.session.bead_id

    @property
    def changes(self) -> tuple[BeadChange, ...]:
        """What changed since this session last read the bead."""
        if self.record is None or self.record.baseline is None:
            # Without a starting point there is nothing to compare with.
            return ()
        return self.snapshot.changes

    def warn_if_missing(self) -> None:
        """Say on stderr which published changes this read could not show."""
        if not self.missing:
            return
        print(
            f"⚠ {self.bead_id} has changes this read could not fetch. "
            "They stay unread; read the bead again to see them:",
            *render_change_lines(self.missing),
            sep="\n",
            file=sys.stderr,
        )

    def list_cleared_changes(self) -> None:
        """List the changes on stderr, for output a program may consume unseen."""
        if not self.changes:
            return
        print(
            f"Changed on {self.bead_id} since your last read:",
            *render_change_lines(self.changes),
            sep="\n",
            file=sys.stderr,
        )

    def save(self) -> None:
        """Record every event in the snapshot as read."""
        event_ids = self.snapshot.event_ids
        try:
            if self.record is None or self.record.baseline is None:
                self.session.update(baseline_event_ids=list(event_ids))
                return
            seen = self.record.seen
            unseen = [event_id for event_id in event_ids if event_id not in seen]
            if unseen:
                self.session.update(read_event_ids=unseen)
        except Exception as exc:  # noqa: BLE001 - the read itself succeeded.
            _logger.warning(
                "Could not record the read of bead %s: %s", self.bead_id, exc
            )


def begin_change_read(
    requested_ids: Sequence[str], *, local_beads_dir: Path | None
) -> _BeadChangeRead | None:
    """Snapshot the assigned bead's changes before it is rendered.

    Returns ``None`` when the caller is no agent with a bead, or when the
    request cannot include that bead. Fetches first when another clone has
    published a change this one lacks.
    """
    session = current_change_session()
    if session is None or not any(
        _may_name(requested, session.bead_id) for requested in requested_ids
    ):
        return None
    try:
        record = session.record()
        seen = record.seen if record is not None else frozenset()
        beads_dir, snapshot = _snapshot(session, local_beads_dir, seen)
        missing = _missing(session, snapshot, seen)
        if missing and _refresh(beads_dir):
            snapshot = session_bead_changes(session, beads_dir, seen)
            missing = _missing(session, snapshot, seen)
    except Exception as exc:  # noqa: BLE001 - an untracked read still prints.
        _logger.warning("Could not check bead %s for changes: %s", session.bead_id, exc)
        return None
    return _BeadChangeRead(session, beads_dir, snapshot, record, missing)


def _snapshot(
    session: BeadChangeSession, local_beads_dir: Path | None, seen: frozenset[str]
) -> tuple[Path, BeadChanges]:
    if local_beads_dir is not None:
        try:
            return local_beads_dir, session_bead_changes(session, local_beads_dir, seen)
        except ValueError:
            # The agent works in one project on a bead another one owns.
            pass
    beads_dir = owning_beads_dir(session.bead_id)
    return beads_dir, session_bead_changes(session, beads_dir, seen)


def _missing(
    session: BeadChangeSession, snapshot: BeadChanges, seen: frozenset[str]
) -> tuple[BeadChange, ...]:
    """Return published, unseen changes that are not in the local snapshot."""
    known = seen.union(snapshot.event_ids)
    return tuple(
        change
        for change in read_change_signal(session.bead_id)
        if change.event_id not in known
    )


def _refresh(beads_dir: Path) -> bool:
    """Sync this clone within the time limit; return whether it is worth rereading."""
    from sase.bead._sync_diagnostics import is_in_tree_beads_dir
    from sase.bead.sync import push_bead_work_launch

    if is_in_tree_beads_dir(beads_dir):
        # Those events travel with the project's own commits.
        return False
    outcome = push_bead_work_launch(
        beads_dir,
        worker_lock_wait=_REFRESH_LIMIT_SECONDS,
        deadline=time.monotonic() + _REFRESH_LIMIT_SECONDS,
    )
    return not outcome.skipped_no_remote


def _may_name(requested: str, bead_id: str) -> bool:
    """Return whether a requested ID could resolve to *bead_id*.

    Shorthand and ``<epic>..`` expansions resolve later, so only another full
    ID is ruled out here.
    """
    text = requested.strip().removeprefix("bead:")
    return text == bead_id or "-" not in text or text.endswith("..")


def show_changes(
    batch: ShowBatch, read: _BeadChangeRead | None, *, local_beads_dir: Path | None
) -> tuple[ShowBatch, _BeadChangeRead | None]:
    """Attach what changed to the assigned bead's entry in *batch*.

    The returned read is ``None`` when the batch does not show that bead from
    the store the snapshot came from, so nothing unseen is recorded as read.
    """
    if read is None:
        return batch, None
    entries = list(batch.entries)
    for index, entry in enumerate(entries):
        origin = entry.origin
        shown_from = local_beads_dir if origin is None else origin.beads_dir
        if (
            entry.issue.id == read.bead_id
            and shown_from is not None
            and shown_from.resolve() == read.beads_dir.resolve()
        ):
            entries[index] = replace(entry, changes_since_read=read.changes)
            return replace(batch, entries=tuple(entries)), read
    return batch, None


__all__ = ["begin_change_read", "show_changes"]
