"""Refuse the commands that finish an agent's turn while changes are unread.

Reading the bead always clears a refusal. People are never refused, and neither
is SASE itself when it closes a bead or answers a gate for someone.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Collection, Sequence

from sase.bead.changes.origin import resolve_bead_event_origin
from sase.bead.changes.render import bead_label, render_change_notice
from sase.bead.changes.session import BeadChangeSession, current_change_session
from sase.bead.changes.unread import unread_bead_changes
from sase.core.bead_changes_facade import BeadChange

_logger = logging.getLogger(__name__)


def refuse_unread_changes(
    command: str, *, closing: Collection[str] | None = None
) -> bool:
    """Print why *command* is refused and return ``True``, or return ``False``.

    Call this before *command* changes anything. *closing* names the beads it
    would close; only the bead the agent tracks is held back.
    """
    if resolve_bead_event_origin() != "agent" or os.environ.get("SASE_TOOL_RUN_ID"):
        # A process inside a tool run is not the agent, so nobody would see why.
        return False
    session = current_change_session()
    if session is None or (closing is not None and session.bead_id not in closing):
        return False
    changes = unread_bead_changes(session)
    if not changes:
        return False
    print(
        f"{command}: refused, and nothing was changed. "
        f"Someone changed {bead_label(session.bead_id, session.role)} "
        "and you have not read it.",
        file=sys.stderr,
    )
    _print_notice(session, changes)
    return True


def _print_notice(session: BeadChangeSession, changes: Sequence[BeadChange]) -> None:
    """Print the notice, then record which changes it showed."""
    print(
        *render_change_notice(session.bead_id, changes, role=session.role),
        sep="\n",
        file=sys.stderr,
        flush=True,
    )
    try:
        session.update(shown_event_ids=[change.event_id for change in changes])
    except Exception as exc:  # noqa: BLE001 - the notice itself was printed.
        _logger.warning(
            "Could not record the notice shown for bead %s: %s", session.bead_id, exc
        )


__all__ = ["refuse_unread_changes"]
