"""The change lines every surface prints: the read, the reminder, the refusals."""

from __future__ import annotations

from collections.abc import Sequence

from sase.core import time as core_time
from sase.core.bead_changes_facade import BeadChange, BeadSessionRole

_MAX_NAME_CHARS = 80
_FIELD_LABELS = {"task_type_fields": "task type fields"}
_STATUS_GLYPHS = {"closed": "✓", "canceled": "✗", "reopened": "○"}


def render_change_lines(
    changes: Sequence[BeadChange], *, indent: str = "  "
) -> list[str]:
    """Return one line per change: what happened, by whom, and when.

    The lines never quote the note or field text. A person's own edits name
    nobody, because the reader expects them from the user.
    """
    rows = [
        (_summary(change), change_time_label(change.timestamp)) for change in changes
    ]
    width = max((len(summary) for summary, _ in rows), default=0)
    return [f"{indent}{summary:<{width}}   {time}".rstrip() for summary, time in rows]


def render_change_notice(
    bead_id: str, changes: Sequence[BeadChange], *, role: BeadSessionRole = "owner"
) -> list[str]:
    """Return the full notice: each unread change, and the command to read them."""
    them = "it" if len(changes) == 1 else "them"
    return [
        _heading(bead_id, changes, role),
        *render_change_lines(changes),
        f"  Read {them} before you continue:",
        f"    {change_read_command(bead_id)}",
    ]


def render_short_change_notice(
    bead_id: str, changes: Sequence[BeadChange], *, role: BeadSessionRole = "owner"
) -> str:
    """Return the one-line notice for changes the full notice already listed."""
    return f"{_heading(bead_id, changes, role)} · {change_read_command(bead_id)}"


def _heading(bead_id: str, changes: Sequence[BeadChange], role: BeadSessionRole) -> str:
    # Changes come oldest first, so a bead reopened since is not canceled.
    statuses = [change.kind for change in changes if change.kind in _STATUS_GLYPHS]
    event = "CANCELED" if statuses and statuses[-1] == "canceled" else "CHANGED"
    count = len(changes)
    noun = "unread change" if count == 1 else "unread changes"
    return f"◈ BEAD {event} · {bead_label(bead_id, role)} · {count} {noun}"


def bead_label(bead_id: str, role: BeadSessionRole) -> str:
    """Return the bead's ID, and tell a follower why it hears about it."""
    return bead_id if role == "owner" else f"{bead_id} (the bead you follow)"


def change_read_command(bead_id: str) -> str:
    """Return the command that shows an agent what changed on its bead."""
    return f'sase bead read {bead_id} -r "Review bead changes"'


def _summary(change: BeadChange) -> str:
    who = _writer(change)
    by_other = "" if change.by_person else f" by {who}"
    edited = ", ".join(_FIELD_LABELS.get(field, field) for field in change.fields)
    match change.kind:
        case "note_added":
            return f"+ note from {who}"
        case "note_edited":
            return f"~ note edited{by_other}"
        case "note_removed":
            return f"- note removed{by_other}"
        case "fields_edited":
            return f"~ {edited or 'text'} edited{by_other}"
        case "closed" | "canceled" | "reopened":
            glyph = _STATUS_GLYPHS[change.kind]
            also = f", {edited} edited" if edited else ""
            return f"{glyph} {change.kind} by {who}{also}"
        case _:
            # A newer core may add kinds; say what is known.
            return f"~ {printable(change.kind).replace('_', ' ')}{by_other}"


def _writer(change: BeadChange) -> str:
    if change.by_person:
        return "the user"
    return printable(change.actor) or "another agent"


def printable(name: str) -> str:
    """Keep a stored name from restyling the terminal it is printed on."""
    return "".join(char for char in name if char.isprintable())[:_MAX_NAME_CHARS]


def change_time_label(timestamp: str) -> str:
    """Return the clock time, with the date in front when it was not today."""
    moment = core_time.parse_local(timestamp)
    if moment is None:
        return ""
    today = moment.date() == core_time.local_now().date()
    return moment.strftime("%H:%M" if today else "%Y-%m-%d %H:%M")


__all__ = [
    "bead_label",
    "change_read_command",
    "change_time_label",
    "printable",
    "render_change_lines",
    "render_change_notice",
    "render_short_change_notice",
]
