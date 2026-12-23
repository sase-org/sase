"""The change lines every surface prints: the read, the reminder, the refusals."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sase.core import time as core_time
from sase.core.bead_changes_facade import BeadChange

_MAX_NAME_CHARS = 80
_FIELD_LABELS = {"task_type_fields": "task type fields"}


def render_change_lines(
    changes: Sequence[BeadChange], *, indent: str = "  "
) -> list[str]:
    """Return one line per change: what happened, by whom, and when.

    The lines never quote the note or field text. A person's own edits name
    nobody, because the reader expects them from the user.
    """
    now = core_time.local_now()
    rows = [
        (_summary(change), _time_label(change.timestamp, now)) for change in changes
    ]
    width = max((len(summary) for summary, _ in rows), default=0)
    return [f"{indent}{summary:<{width}}   {time}".rstrip() for summary, time in rows]


def _summary(change: BeadChange) -> str:
    who = _writer(change)
    by_other = "" if change.origin in {"human", "bridge"} else f" by {who}"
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
            glyph = {"closed": "✓", "canceled": "✗", "reopened": "○"}[change.kind]
            also = f", {edited} edited" if edited else ""
            return f"{glyph} {change.kind} by {who}{also}"
        case _:
            # A newer core may add kinds; say what is known.
            return f"~ {_printable(change.kind).replace('_', ' ')}{by_other}"


def _writer(change: BeadChange) -> str:
    if change.origin in {"human", "bridge"}:
        return "the user"
    return _printable(change.actor) or "another agent"


def _printable(name: str) -> str:
    """Keep a stored name from restyling the terminal it is printed on."""
    return "".join(char for char in name if char.isprintable())[:_MAX_NAME_CHARS]


def _time_label(timestamp: str, now: datetime) -> str:
    moment = core_time.parse_local(timestamp)
    if moment is None:
        return ""
    today = moment.date() == now.date()
    return moment.strftime("%H:%M" if today else "%Y-%m-%d %H:%M")


__all__ = ["render_change_lines"]
