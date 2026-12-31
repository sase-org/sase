"""Publish what changed on a bead, so a running agent can notice cheaply.

A write publishes once it is committed and its push was attempted, because the
agent that has to read it usually works from another clone. A sync publishes
what it brought in from elsewhere, for beads an agent session is following.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from sase.bead.changes.session import (
    OTHER_AGENTS_MUST_READ,
    current_change_session,
    own_event_ids,
)
from sase.core.bead_changes_facade import (
    list_session_records,
    publish_change_signal,
    query_bead_changes,
    tracked_bead_ids,
)

_logger = logging.getLogger(__name__)

#: Holds the last commit whose changes were published from this clone. A pull
#: that does not publish is then caught up by the next sync that does.
_PUBLISHED_HEAD_MARKER = "sase-bead-changes.head"


def record_own_changes(beads_dir: Path, bead_ids: Iterable[str]) -> None:
    """Record what the current session just wrote on the bead it tracks.

    Call this before anything publishes the write, or the agent's own change
    looks unread until it is recorded.
    """
    session = current_change_session()
    if session is None or session.bead_id not in set(bead_ids):
        return
    try:
        record = session.record()
        seen = record.seen if record is not None else frozenset()
        written = own_event_ids(session, beads_dir, seen)
        if written:
            session.update(written_event_ids=written)
    except Exception as exc:  # noqa: BLE001 - the write itself already succeeded.
        _logger.warning(
            "Could not record this session's changes on bead %s: %s",
            session.bead_id,
            exc,
        )


def publish_changes(beads_dir: Path, bead_ids: Iterable[str]) -> None:
    """Publish the must-read changes on each bead."""
    for bead_id in dict.fromkeys(bead_ids):
        try:
            found = query_bead_changes(
                beads_dir, bead_id, other_agents=OTHER_AGENTS_MUST_READ
            )
            if found.changes:
                publish_change_signal(bead_id, found.changes)
        except Exception as exc:  # noqa: BLE001 - the write itself already succeeded.
            _logger.warning("Could not publish changes on bead %s: %s", bead_id, exc)


@contextmanager
def publish_synced_changes(beads_dir: Path) -> Iterator[None]:
    """Publish what a sync inside this block brings into *beads_dir*."""
    before = _head(beads_dir)
    try:
        yield
    finally:
        try:
            _publish_since(beads_dir, before)
        except Exception as exc:  # noqa: BLE001 - never mask the sync's outcome.
            _logger.warning("Could not publish synced bead changes: %s", exc)


def _publish_since(beads_dir: Path, before: str | None) -> None:
    tracked = tracked_bead_ids()
    after = _head(beads_dir)
    if not tracked or after is None:
        return
    from sase.bead._sync_worker_common import resolve_git_dir

    marker = resolve_git_dir(beads_dir) / _PUBLISHED_HEAD_MARKER
    base = _read_marker(marker) or before
    if base == after:
        return
    changed = _changed_streams(beads_dir, base, after)
    publish_changes(
        beads_dir,
        [
            bead_id
            for bead_id in tracked
            if (changed is None or not changed.isdisjoint(_lineage(bead_id)))
            and _is_followed(bead_id)
        ],
    )
    marker.write_text(f"{after}\n", encoding="utf-8")


def _is_followed(bead_id: str) -> bool:
    """Return whether a session that has not finished tracks *bead_id*."""
    return any(not record.has_cutoff for record in list_session_records(bead_id))


def _lineage(bead_id: str) -> set[str]:
    """Return *bead_id* and its ancestors; any of their streams may hold it."""
    parts = bead_id.split(".")
    return {".".join(parts[:end]) for end in range(1, len(parts) + 1)}


def _changed_streams(beads_dir: Path, base: str | None, head: str) -> set[str] | None:
    """Return the event streams that differ between two commits.

    ``None`` means the difference is unknown, for example because *base* was
    rebased away and pruned. Every followed bead is then checked once.
    """
    from sase.sdd._repository_health import default_git_runner

    if base is None:
        return None
    result = default_git_runner(
        beads_dir,
        ["diff", "--name-only", "--no-renames", base, head, "--", "events/streams"],
        op="bead.changes.diff",
    )
    if result.returncode != 0:
        return None
    return {
        Path(line).stem
        for line in result.stdout.splitlines()
        if line.endswith(".jsonl")
    }


def _head(beads_dir: Path) -> str | None:
    from sase.bead._sync_worker_common import rev_parse_head
    from sase.sdd._repository_health import default_git_runner

    return rev_parse_head(beads_dir, default_git_runner, op="bead.changes.head")


def _read_marker(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


__all__ = ["publish_changes", "publish_synced_changes", "record_own_changes"]
