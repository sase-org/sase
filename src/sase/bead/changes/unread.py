"""What an agent session still has to read on the bead it tracks.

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
from sase.core.bead_changes_facade import (
    BeadChange,
    BeadChanges,
    BeadSessionRecord,
    read_change_signal,
)

_logger = logging.getLogger(__name__)

#: Longest a command waits to fetch a change another clone has published.
_REFRESH_LIMIT_SECONDS = 30.0

#: Longest the end of a turn waits for a last look at the shared store.
_FINISHING_REFRESH_LIMIT_SECONDS = 10.0


def unread_bead_changes(
    session: BeadChangeSession,
    *,
    cwd: Path | None = None,
    refresh: bool = False,
) -> tuple[BeadChange, ...]:
    """Return the changes *session* has to read before it may finish.

    Fetches first when another clone has published a change this one lacks, or
    always with *refresh*, which also finds changes from another machine. Once
    finishing has started, only the changes it was started with count. A store
    or record that cannot be read means nothing is known to be unread.
    """
    try:
        record = session.record()
        if record is None or record.baseline is None:
            return ()
        if record.cutoff is not None:
            # Every change in the cutoff is already in this clone.
            found = session_bead_changes(
                session, owning_beads_dir(session.bead_id, cwd), record.seen
            )
            return tuple(
                change for change in found.changes if change.event_id in record.cutoff
            )
        return _find_unread(
            session, record, cwd, refresh=refresh, limit=_REFRESH_LIMIT_SECONDS
        )
    except Exception as exc:  # noqa: BLE001 - tracking never blocks its caller.
        _logger.warning(
            "Could not check bead %s for unread changes: %s", session.bead_id, exc
        )
        return ()


def start_finishing(
    session: BeadChangeSession, *, cwd: Path | None = None
) -> tuple[BeadChange, ...]:
    """Save which changes *session* must have read to finish, and return them.

    Looks at the shared store once first. A change that arrives later is too
    late for this session and never holds it back. Finishing twice keeps the
    first cutoff.
    """
    try:
        record = session.record()
        if record is None or record.baseline is None:
            return ()
        if record.cutoff is None:
            changes = _find_unread(
                session,
                record,
                cwd,
                refresh=True,
                limit=_FINISHING_REFRESH_LIMIT_SECONDS,
            )
            session.update(cutoff_event_ids=[change.event_id for change in changes])
            return changes
    except Exception as exc:  # noqa: BLE001 - an untracked agent still finishes.
        _logger.warning(
            "Could not save what bead %s still has unread: %s", session.bead_id, exc
        )
        return ()
    return unread_bead_changes(session, cwd=cwd)


def _find_unread(
    session: BeadChangeSession,
    record: BeadSessionRecord,
    cwd: Path | None,
    *,
    refresh: bool,
    limit: float,
) -> tuple[BeadChange, ...]:
    beads_dir = owning_beads_dir(session.bead_id, cwd)
    if refresh:
        _refresh(beads_dir, limit)
    found, missing = fetch_missing_changes(
        session,
        beads_dir,
        session_bead_changes(session, beads_dir, record.seen),
        record.seen,
        refresh=not refresh,
    )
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
        if change.event_id not in known and session.must_read(change)
    )


def _refresh(beads_dir: Path, limit: float = _REFRESH_LIMIT_SECONDS) -> bool:
    """Sync this clone within *limit* seconds; return whether to reread it."""
    from sase.bead._sync_diagnostics import is_in_tree_beads_dir
    from sase.bead.sync import push_bead_work_launch

    if is_in_tree_beads_dir(beads_dir):
        # Those events travel with the project's own commits.
        return False
    outcome = push_bead_work_launch(
        beads_dir,
        worker_lock_wait=limit,
        deadline=time.monotonic() + limit,
    )
    return not outcome.skipped_no_remote


__all__ = ["fetch_missing_changes", "start_finishing", "unread_bead_changes"]
