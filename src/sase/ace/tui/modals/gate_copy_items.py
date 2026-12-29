"""Pure presentation helpers for the notification-gate copy panel.

Rows, keys, and previews come from ``question_copy_items`` so a gate panel
reads like the question one. Two things differ on purpose: ``p`` belongs to the
gate's preview document rather than to a value, and nothing the detector found
is ever preselected: the panel opens on the next snippet the author declared, or
on the whole notes when there is none.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from textual.content import Content

from sase.core.question_copy_facade import QuestionCopyCandidate, QuestionCopyItem

from .copy_as_types import CopyAsContext, CopyAsRow, CopyAsSection
from .question_copy_items import (
    ALL_SNIPPETS_KEY,
    ALL_SNIPPETS_TARGET,
    FOUND_IN_TEXT_SECTION_ID,
    SNIPPET_KEY_POOL,
    SNIPPETS_SECTION_ID,
    allocate_copy_keys,
    build_all_snippets_copy_rows,
    build_detected_copy_rows,
    build_snippet_copy_rows,
    build_unavailable_copy_rows,
    copy_panel_footer,
    first_line_summary,
    first_uncopied_snippet_key,
    marked_text_for_target,
    truncate_preview_text,
    unknown_copy_key_message,
)
from .question_pane_cues import KEYCAP_STYLE, UNCOPIED_CHIP_STYLE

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
    snippets: tuple[QuestionCopyItem, ...] = ()
    unavailable: int = 0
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


def build_gate_copy_cue(
    key: str | None, *, snippets: int = 0, unavailable: int = 0, found: int = 0
) -> Content | None:
    """Return the cue under Context, such as ``Copy · 2 snippets · 3 found · y``.

    ``None`` means the gate has no value to offer, so it shows no cue. "Copy"
    wears the same chip as a declared value and the key wears the shelf's
    keycap, because plain teal text disappears on a light surface.
    """
    counts = _value_counts(snippets, unavailable, found)
    if not counts:
        return None
    parts: list[str | tuple[str, str]] = [("Copy", UNCOPIED_CHIP_STYLE)]
    parts.extend((f" · {count}", "$foreground-muted") for count in counts)
    if key is not None:
        parts.extend([(" · ", "$foreground-muted"), (key, KEYCAP_STYLE)])
    return Content.assemble(*parts)


def build_gate_copy_context(snapshot: GateCopySnapshot) -> CopyAsContext:
    """Build the sectioned palette context for one gate snapshot."""
    snippets, copied = snapshot.snippets, snapshot.copied_texts
    keys = allocate_copy_keys(len(snippets) + len(snapshot.found), GATE_VALUE_KEY_POOL)
    snippet_keys, found_keys = keys[: len(snippets)], keys[len(snippets) :]
    all_rows = build_all_snippets_copy_rows(snippets, copied)
    rows = [
        *build_snippet_copy_rows(snippet_keys, snippets, copied),
        *build_unavailable_copy_rows(snapshot.unavailable),
        *build_detected_copy_rows(found_keys, snapshot.found, copied),
        *all_rows,
        _notes_row(snapshot.notes_text),
    ]
    fixed_keys = [ALL_SNIPPETS_KEY] if all_rows else []
    fixed_keys.append(NOTES_KEY)
    if snapshot.preview_text is not None:
        rows.append(_preview_row(snapshot, snapshot.preview_text))
        fixed_keys.append(PREVIEW_KEY)

    initial = first_uncopied_snippet_key(snippet_keys, snippets, copied) or next(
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
            CopyAsSection(id=SNIPPETS_SECTION_ID, title="SNIPPETS", dim=True),
            CopyAsSection(
                id=FOUND_IN_TEXT_SECTION_ID, title="FOUND IN NOTES", dim=True
            ),
            CopyAsSection(id=_GATE_SECTION_ID, title="GATE", dim=True),
        ),
        footer=copy_panel_footer(keys, len(snippets)),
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
    if row.target == ALL_SNIPPETS_TARGET:
        return f"{len(snapshot.snippets)} snippets"
    return row.label or row.preview


def gate_copied_texts(row: CopyAsRow, snapshot: GateCopySnapshot) -> set[str]:
    """Return the values that copying *row* checks off."""
    if row.target == ALL_SNIPPETS_TARGET:
        return {item.text for item in snapshot.snippets}
    return marked_text_for_target(row.target)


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


def _value_counts(snippets: int, unavailable: int, found: int) -> list[str]:
    """Describe what a gate offers, leaving out whatever it has none of."""
    counts: list[str] = []
    if snippets:
        counts.append(
            f"{snippets} snippet" if snippets == 1 else f"{snippets} snippets"
        )
    if unavailable:
        counts.append(f"{unavailable} unavailable")
    if found:
        counts.append(f"{found} found")
    return counts


def _subtitle(snapshot: GateCopySnapshot) -> str:
    counts = _value_counts(
        len(snapshot.snippets), snapshot.unavailable, len(snapshot.found)
    )
    texts = [item.text for item in snapshot.snippets]
    texts.extend(item.text for item in snapshot.found)
    copied = sum(1 for text in texts if text in snapshot.copied_texts)
    if copied:
        counts.append(f"{copied} copied")
    tail = ", ".join(counts) or "nothing found in the notes"
    return f"{truncate_preview_text(snapshot.headline)} · {tail}"


__all__ = [
    "GATE_COPY_KEY",
    "GATE_VALUE_KEY_POOL",
    "GateCopySnapshot",
    "build_gate_copy_context",
    "build_gate_copy_cue",
    "gate_copied_texts",
    "gate_copy_toast_label",
    "join_gate_notes",
]
