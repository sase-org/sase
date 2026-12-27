"""Pure presentation helpers for the notification-gate copy panel.

Rows, keys, and previews come from ``question_copy_items`` so a gate panel
reads like the question one. Two things differ on purpose: ``p`` belongs to the
gate's preview document rather than to a value, and nothing the detector found
is ever preselected, because on a gate the panel opens on the whole notes.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from textual.content import Content

from sase.core.question_copy_facade import QuestionCopyCandidate

from .copy_as_types import CopyAsContext, CopyAsRow, CopyAsSection
from .question_copy_items import (
    FOUND_IN_TEXT_SECTION_ID,
    SNIPPET_KEY_POOL,
    allocate_copy_keys,
    build_detected_copy_rows,
    copy_panel_footer,
    first_line_summary,
    truncate_preview_text,
    unknown_copy_key_message,
)
from .question_pane_cues import TEAL

GATE_COPY_KEY = "y"
NOTES_KEY = "t"
PREVIEW_KEY = "p"
GATE_VALUE_KEY_POOL: tuple[str, ...] = tuple(
    key for key in SNIPPET_KEY_POOL if key != PREVIEW_KEY
)

_GATE_SECTION_ID = "gate"
_NOTES_TARGET = "gate-notes"
_PREVIEW_TARGET = "gate-preview"


@dataclass(frozen=True)
class GateCopySnapshot:
    """Everything the gate copy panel needs, captured before it opens."""

    headline: str
    notes_text: str
    found: tuple[QuestionCopyCandidate, ...] = ()
    preview_name: str | None = None
    preview_text: str | None = None
    preview_blocked: str | None = None
    copied_texts: frozenset[str] = frozenset()


def join_gate_notes(notes: Sequence[str]) -> str:
    """Return the notes as the gate shows them: one after another, by line.

    Detection, display, and the ``t`` row all read this one text, so a found
    value is always something the reviewer can see and ``t`` can copy.
    """
    return "\n".join(notes)


def build_gate_copy_cue(found: int, key: str | None) -> Content:
    """Return the one-line cue under Context, such as ``Copy · 5 found · y``."""
    parts: list[str | tuple[str, str]] = [
        ("Copy", f"bold {TEAL}"),
        (f" · {found} found", "$text-muted"),
    ]
    if key is not None:
        parts.extend([(" · ", "$text-muted"), (key, f"bold {TEAL}")])
    return Content.assemble(*parts)


def build_gate_copy_context(snapshot: GateCopySnapshot) -> CopyAsContext:
    """Build the sectioned palette context for one gate snapshot."""
    keys = allocate_copy_keys(len(snapshot.found), GATE_VALUE_KEY_POOL)
    rows = build_detected_copy_rows(keys, snapshot.found, snapshot.copied_texts)
    rows.append(_notes_row(snapshot.notes_text))
    fixed_keys = [NOTES_KEY]
    if snapshot.preview_text is not None:
        rows.append(_preview_row(snapshot, snapshot.preview_text))
        fixed_keys.append(PREVIEW_KEY)

    initial = next(
        (
            row.key
            for row in rows
            if row.section == _GATE_SECTION_ID and row.disabled_reason is None
        ),
        None,
    )
    return CopyAsContext(
        group="gate",
        subtitle=_subtitle(snapshot),
        unknown_context="gate",
        rows=tuple(rows),
        title="Copy from gate",
        sections=(
            CopyAsSection(
                id=FOUND_IN_TEXT_SECTION_ID, title="FOUND IN NOTES", dim=True
            ),
            CopyAsSection(id=_GATE_SECTION_ID, title="GATE", dim=True),
        ),
        footer=copy_panel_footer(keys),
        unknown_key_message=unknown_copy_key_message(keys, tuple(fixed_keys)),
        initial_row_key=initial,
        key_width=3,
        label_width=max(len(row.label) for row in rows),
        preview_pane=True,
        show_marker_gutter=True,
    )


def gate_copy_toast_label(row: CopyAsRow, snapshot: GateCopySnapshot) -> str:
    """Return the clipboard toast label for a chosen gate row."""
    if row.target == _NOTES_TARGET:
        return "gate notes"
    if row.target == _PREVIEW_TARGET:
        return snapshot.preview_name or "preview document"
    return row.label or row.preview


def _notes_row(notes_text: str) -> CopyAsRow:
    empty = not notes_text.strip()
    return CopyAsRow(
        key=NOTES_KEY,
        key_display=NOTES_KEY,
        target=_NOTES_TARGET,
        label="Notes",
        section=_GATE_SECTION_ID,
        value=notes_text,
        preview=(
            "no notes"
            if empty
            else truncate_preview_text(first_line_summary(notes_text)[0])
        ),
        disabled_reason="This gate has no notes to copy" if empty else None,
    )


def _preview_row(snapshot: GateCopySnapshot, preview_text: str) -> CopyAsRow:
    # A blocked document has no value at all, so no path can copy a partial one.
    blocked = snapshot.preview_blocked
    return CopyAsRow(
        key=PREVIEW_KEY,
        key_display=PREVIEW_KEY,
        target=_PREVIEW_TARGET,
        label="Preview",
        section=_GATE_SECTION_ID,
        value=None if blocked else preview_text,
        preview=blocked or truncate_preview_text(snapshot.preview_name or "Preview"),
        disabled_reason=blocked,
    )


def _subtitle(snapshot: GateCopySnapshot) -> str:
    total = len(snapshot.found)
    if total == 0:
        tail = "nothing found in the notes"
    else:
        tail = f"{total} found"
        copied = sum(1 for item in snapshot.found if item.text in snapshot.copied_texts)
        if copied:
            tail += f", {copied} copied"
    return f"{truncate_preview_text(snapshot.headline)} · {tail}"


__all__ = [
    "GATE_COPY_KEY",
    "GATE_VALUE_KEY_POOL",
    "GateCopySnapshot",
    "build_gate_copy_context",
    "build_gate_copy_cue",
    "gate_copy_toast_label",
    "join_gate_notes",
]
