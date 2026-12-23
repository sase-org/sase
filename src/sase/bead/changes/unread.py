"""What an agent session still has to read on its bead.

Only a change the bead store confirms counts. A published change that this clone
cannot fetch does not: reading the bead could not clear it, so an agent held to
it could never finish.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

from sase.bead.changes.session import (
    BeadChangeSession,
    owning_beads_dir,
    session_bead_changes,
)
from sase.core.bead_changes_facade import BeadChange, BeadChanges, read_change_signal

_logger = logging.getLogger(__name__)

#: Longest a command waits to fetch a change another clone has published.
_REFRESH_LIMIT_SECONDS = 30.0


def unread_bead_changes(
    session: BeadChangeSession,
    *,
    cwd: Path | None = None,
    refresh: bool = False,
) -> tuple[BeadChange, ...]:
    """Return the changes *session* has to read before it may finish.

    Fetches first when another clone has published a change this one lacks, or
    always with *refresh*, which also finds changes from another machine. A
    store or record that cannot be read means nothing is known to be unread.
    """
    try:
        record = session.record()
        if record is None or record.baseline is None:
            return ()
        beads_dir = owning_beads_dir(session.bead_id, cwd)
        if refresh:
            _refresh(beads_dir)
        found, missing = fetch_missing_changes(
            session,
            beads_dir,
            session_bead_changes(session, beads_dir, record.seen),
            record.seen,
            refresh=not refresh,
        )
    except Exception as exc:  # noqa: BLE001 - tracking never blocks its caller.
        _logger.warning(
            "Could not check bead %s for unread changes: %s", session.bead_id, exc
        )
        return ()
    if missing:
        _logger.warning(
            "Bead %s has %d published change(s) this clone could not fetch",
            session.bead_id,
            len(missing),
        )
    return found.changes


def fetch_missing_changes(
    session: BeadChangeSession,
    beads_dir: Path,
    snapshot: BeadChanges,
    seen: frozenset[str],
    *,
    refresh: bool = True,
) -> tuple[BeadChanges, tuple[BeadChange, ...]]:
    """Bring published changes that *snapshot* lacks into this clone.

    Returns the snapshot to use and the changes that are still missing.
    """
    missing = _missing(session, snapshot, seen)
    if missing and refresh and _refresh(beads_dir):
        snapshot = session_bead_changes(session, beads_dir, seen)
        missing = _missing(session, snapshot, seen)
    return snapshot, missing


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


__all__ = ["fetch_missing_changes", "unread_bead_changes"]
