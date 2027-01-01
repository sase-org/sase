"""Bead changes at the end of a turn: the context's list and the host's check.

Lives here so a monitor supervisor preloads it with the other finalizer modules.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from sase.bead.changes.render import change_read_command
from sase.bead.changes.session import (
    current_change_session,
    owning_beads_dir,
    run_change_session,
    session_bead_changes,
)
from sase.bead.contribution_draft import contribute_command
from sase.bead.changes.unread import fetch_missing_changes, unread_bead_changes

_logger = logging.getLogger(__name__)

BEAD_CHANGES_CONTEXT_FIELD = "bead_changes"

#: Code of a run whose agent finished without reading a change to its bead.
BEAD_CHANGES_UNREAD_CODE = "bead_changes_unread"


def bead_changes_context() -> dict[str, Any] | None:
    """Return what is unread and what this turn has read, for the root agent.

    A helper's read clears a change for the whole turn, so the parent needs the
    second list to learn about it. ``None`` when no bead is being tracked.
    """
    session = current_change_session()
    if session is None:
        return None
    try:
        record = session.record()
        if record is None or record.baseline is None:
            return None
        beads_dir = owning_beads_dir(session.bead_id)
        everything = frozenset[str]()
        found, _ = fetch_missing_changes(
            session,
            beads_dir,
            session_bead_changes(session, beads_dir, everything),
            everything,
        )
        started = _turn_started_at()
        return {
            "bead_id": session.bead_id,
            **(
                {}
                if session.is_owner
                else {
                    "role": session.role,
                    "contribute_command": contribute_command(session.bead_id),
                }
            ),
            "unread": [
                change.to_wire()
                for change in found.changes
                if change.event_id not in record.seen
            ],
            "read_this_turn": [
                {**change.to_wire(), "read_at": record.read_at[change.event_id]}
                for change in found.changes
                if change.event_id in record.read_at
                and _instant(record.read_at[change.event_id]) >= started
            ],
            "read_command": change_read_command(session.bead_id),
        }
    except Exception as exc:  # noqa: BLE001 - the context is useful without it.
        _logger.warning(
            "Could not list the changes on bead %s: %s", session.bead_id, exc
        )
        return None


def run_has_unread_bead_changes(
    artifacts_dir: str, *, workspace_dir: str | None, refresh: bool = False
) -> bool:
    """Return whether the session that owns a run left bead changes unread."""
    session = run_change_session(artifacts_dir)
    return session is not None and bool(
        unread_bead_changes(
            session,
            cwd=Path(workspace_dir) if workspace_dir else None,
            refresh=refresh,
        )
    )


def _turn_started_at() -> datetime:
    from sase.agent.identity import resolve_observation_window_start

    return _instant(resolve_observation_window_start())


def _instant(value: str) -> datetime:
    return datetime.fromisoformat(value)


__all__ = [
    "BEAD_CHANGES_CONTEXT_FIELD",
    "BEAD_CHANGES_UNREAD_CODE",
    "bead_changes_context",
    "run_has_unread_bead_changes",
]
