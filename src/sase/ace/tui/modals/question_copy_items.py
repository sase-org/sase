"""Pure presentation helpers for the question copy panel.

``user_question_modal.py`` is close to the ``toobig`` limit, so all row
construction, key allocation, and truncation lives here where it can be
unit-tested without a TUI. The public row, key, and preview helpers also build
the gate copy panel (``gate_copy_items.py``), so the two panels stay alike.
"""

from __future__ import annotations

from dataclasses import dataclass

from sase.core.question_copy_facade import (
    QuestionCopyCandidate,
    QuestionCopyItem,
)

from .copy_as_types import CopyAsContext, CopyAsRow, CopyAsSection

SNIPPET_KEY_POOL: tuple[str, ...] = tuple("1234567890") + tuple("bcdefghilmnprsuvwxz")
RESERVED_PANEL_KEYS: frozenset[str] = frozenset({"a", "j", "k", "o", "q", "t", "y"})

SNIPPETS_SECTION_ID = "snippets"
FOUND_IN_TEXT_SECTION_ID = "found-in-text"
QUESTION_SECTION_ID = "question"

ALL_SNIPPETS_KEY = "a"
ALL_SNIPPETS_TARGET = "all"

_SNIPPET_TARGET_PREFIX = "snippet:"
_DETECTED_TARGET_PREFIX = "detected:"

_ROW_PREVIEW_MAX_CHARS = 48
_TOAST_VALUE_MAX_CHARS = 48

assert not (set(SNIPPET_KEY_POOL) & RESERVED_PANEL_KEYS), (
    "snippet key pool must never include reserved panel keys"
)
assert len(SNIPPET_KEY_POOL) == 29


def allocate_copy_keys(
    count: int, pool: tuple[str, ...] = SNIPPET_KEY_POOL
) -> tuple[str, ...]:
    """Return stable keys, leaving overflow rows reachable by navigation."""
    if count < 0:
        raise ValueError("count must be non-negative")
    return pool[:count] + ("",) * max(0, count - len(pool))


def first_line_summary(value: str) -> tuple[str, int]:
    """Return the first non-empty line and the count of remaining lines."""
    lines = value.split("\n")
    first = ""
    first_idx = 0
    for idx, line in enumerate(lines):
        if line.strip():
            first = line
            first_idx = idx
            break
    else:
        first = lines[0] if lines else ""
        first_idx = 0
    remaining = len(lines) - first_idx - 1
    return first, max(0, remaining)


def truncate_preview_text(text: str, max_chars: int = _ROW_PREVIEW_MAX_CHARS) -> str:
    """Truncate one line for a palette row preview.

    A lone path (starting with ``/`` or ``~/``) is middle-truncated so the root
    and the distinctive trailing segments survive. Everything else is
    end-truncated with an ellipsis. That includes a command that starts with a
    path: cutting its middle would show a later argument as if it were run.
    """
    if len(text) <= max_chars:
        return text
    if text.startswith(("/", "~/")) and not any(char.isspace() for char in text):
        parts = text.split("/")
        root = (
            parts[0] if parts[0] != "" else "/" + (parts[1] if len(parts) > 1 else "")
        )
        trailing = parts[2:] if parts[0] == "" else parts[1:]
        if not trailing:
            return text[: max_chars - 1] + "…"
        kept: list[str] = []
        for segment in reversed(trailing):
            candidate = kept + [segment]
            trial = root + "/…" + "".join("/" + s for s in reversed(candidate))
            if len(trial) <= max_chars:
                kept = candidate
            else:
                break
        if kept:
            return root + "/…" + "".join("/" + s for s in reversed(kept))
    return text[: max_chars - 1] + "…"


def _row_preview_for_value(value: str) -> tuple[str, str | None]:
    """Return ``(preview, badge)`` for one exact copy value."""
    first, remaining = first_line_summary(value)
    preview = truncate_preview_text(first)
    badge = f"+{remaining} lines" if remaining else None
    return preview, badge


def _copy_key_summary(keys: tuple[str, ...]) -> str:
    """Summarize the stable key pool without implying reserved keys exist."""
    if len(keys) <= 1:
        return keys[0] if keys else ""
    if len(keys) <= 9:
        return f"{keys[0]}–{keys[-1]}"

    parts = ["1–9", "0"]
    letter_keys = keys[10:]
    if letter_keys:
        start = previous = letter_keys[0]
        for key in letter_keys[1:]:
            if ord(key) == ord(previous) + 1:
                previous = key
                continue
            parts.append(start if start == previous else f"{start}–{previous}")
            start = previous = key
        parts.append(start if start == previous else f"{start}–{previous}")
    return ", ".join(parts)


def snippet_toast_label(item: QuestionCopyItem) -> str:
    """Return the clipboard toast label for one snippet."""
    if item.label:
        return item.label
    first, _ = first_line_summary(item.text)
    return truncate_preview_text(first, _TOAST_VALUE_MAX_CHARS)


@dataclass(frozen=True)
class QuestionCopySnapshot:
    """Everything the copy panel needs, captured before it opens."""

    question_index: int
    total_questions: int
    header: str
    question_text: str
    highlighted_label: str | None
    highlighted_description: str | None
    highlighted_is_other: bool
    has_options: bool
    items: tuple[QuestionCopyItem, ...]
    unavailable: int
    copied_texts: frozenset[str]
    qa_value: str
    detected_items: tuple[QuestionCopyCandidate, ...] = ()


def _subtitle(snapshot: QuestionCopySnapshot) -> str:
    position = f"Q{snapshot.question_index + 1}/{snapshot.total_questions}"
    total = len(snapshot.items)
    if total == 0:
        tail = "no snippets"
    else:
        copied = sum(1 for item in snapshot.items if item.text in snapshot.copied_texts)
        tail = f"{copied} of {total} snippets copied"
    if snapshot.header:
        return f"{position} · {snapshot.header} · {tail}"
    return f"{position} · {tail}"


def copy_panel_footer(item_keys: tuple[str, ...], declared_count: int = 0) -> str:
    """Return the panel footer for its value keys and declared snippets."""
    parts: list[str] = []
    copy_keys = tuple(key for key in item_keys if key)
    if copy_keys:
        parts.append(f"{_copy_key_summary(copy_keys)} copy")
    if declared_count >= 2:
        parts.append("a all")
    parts.extend(["⏎ highlighted", "j/k move", "esc close"])
    return " · ".join(parts)


def unknown_copy_key_message(
    item_keys: tuple[str, ...], fixed_keys: tuple[str, ...]
) -> str:
    """Return the toast that lists every key the open panel accepts."""
    keys = [key for key in item_keys if key]
    keys.extend(fixed_keys)
    return f"Unknown copy key — use {', '.join(keys)}"


def build_snippet_copy_rows(
    keys: tuple[str, ...],
    items: tuple[QuestionCopyItem, ...],
    copied: frozenset[str],
) -> list[CopyAsRow]:
    """Return one ``SNIPPETS`` row per declared value."""
    rows: list[CopyAsRow] = []
    for key, item in zip(keys, items, strict=True):
        preview, badge = _row_preview_for_value(item.text)
        rows.append(
            CopyAsRow(
                key=key,
                key_display=key,
                target=f"{_SNIPPET_TARGET_PREFIX}{item.text}",
                label=item.label or "",
                section=SNIPPETS_SECTION_ID,
                marker="✓" if item.text in copied else None,
                badge=badge,
                value=item.text,
                preview=preview,
            )
        )
    return rows


def build_unavailable_copy_rows(unavailable: int) -> list[CopyAsRow]:
    """Return the disabled row for malformed stored snippets, if there are any."""
    if unavailable <= 0:
        return []
    noun = "snippet" if unavailable == 1 else "snippets"
    return [
        CopyAsRow(
            key="unavailable",
            key_display=" ",
            target="unavailable",
            label=f"{unavailable} {noun} unavailable",
            section=SNIPPETS_SECTION_ID,
            preview="malformed copy metadata",
            disabled_reason=(
                f"{unavailable} {noun} unavailable — malformed copy metadata"
            ),
        )
    ]


def build_all_snippets_copy_rows(
    items: tuple[QuestionCopyItem, ...], copied: frozenset[str]
) -> list[CopyAsRow]:
    """Return the ``a`` row, which exists only for two or more snippets."""
    total = len(items)
    if total < 2:
        return []
    return [
        CopyAsRow(
            key=ALL_SNIPPETS_KEY,
            key_display=ALL_SNIPPETS_KEY,
            target=ALL_SNIPPETS_TARGET,
            label=f"All {total} snippets",
            section=SNIPPETS_SECTION_ID,
            marker="✓" if all(item.text in copied for item in items) else None,
            value="\n".join(item.text for item in items),
            preview=f"one per line · {total} lines",
        )
    ]


def first_uncopied_snippet_key(
    keys: tuple[str, ...],
    items: tuple[QuestionCopyItem, ...],
    copied: frozenset[str],
) -> str | None:
    """Return the key of the snippet to paste next, or ``None`` when all are."""
    return next(
        (key for key, item in zip(keys, items, strict=True) if item.text not in copied),
        None,
    )


def build_detected_copy_rows(
    keys: tuple[str, ...],
    candidates: tuple[QuestionCopyCandidate, ...],
    copied: frozenset[str],
) -> list[CopyAsRow]:
    """Return one ``FOUND IN …`` row per automatically detected value."""
    rows: list[CopyAsRow] = []
    for key, candidate in zip(keys, candidates, strict=True):
        first, remaining = first_line_summary(candidate.text)
        preview = truncate_preview_text(first)
        if remaining:
            preview += f"  +{remaining} lines"
        rows.append(
            CopyAsRow(
                key=key,
                key_display=key or " ",
                target=f"{_DETECTED_TARGET_PREFIX}{candidate.text}",
                label="",
                section=FOUND_IN_TEXT_SECTION_ID,
                marker="✓" if candidate.text in copied else None,
                badge=candidate.kind,
                value=candidate.text,
                preview=preview,
            )
        )
    return rows


def marked_text_for_target(target: str) -> set[str]:
    """Return the snippet or found value a copied row should check off."""
    for prefix in (_SNIPPET_TARGET_PREFIX, _DETECTED_TARGET_PREFIX):
        if target.startswith(prefix):
            return {target[len(prefix) :]}
    return set()


def build_question_copy_context(snapshot: QuestionCopySnapshot) -> CopyAsContext:
    """Build the sectioned palette context for one question snapshot."""
    items = snapshot.items
    snippet_keys = allocate_copy_keys(len(items))
    detected_keys = allocate_copy_keys(len(items) + len(snapshot.detected_items))[
        len(items) :
    ]
    all_item_keys = snippet_keys + detected_keys
    total = len(items)
    copied = snapshot.copied_texts

    rows = build_snippet_copy_rows(snippet_keys, items, copied)
    rows.extend(build_unavailable_copy_rows(snapshot.unavailable))
    rows.extend(
        build_detected_copy_rows(detected_keys, snapshot.detected_items, copied)
    )
    rows.extend(build_all_snippets_copy_rows(items, copied))

    question_first, _ = first_line_summary(snapshot.question_text)
    rows.append(
        CopyAsRow(
            key="t",
            key_display="t",
            target="question",
            label="Question text",
            section=QUESTION_SECTION_ID,
            value=snapshot.question_text,
            preview=truncate_preview_text(question_first),
        )
    )

    if not snapshot.has_options:
        rows.append(
            CopyAsRow(
                key="o",
                key_display="o",
                target="option",
                label="Highlighted option",
                section=QUESTION_SECTION_ID,
                preview="no options",
                disabled_reason="No options to copy",
            )
        )
    elif snapshot.highlighted_is_other or snapshot.highlighted_label is None:
        rows.append(
            CopyAsRow(
                key="o",
                key_display="o",
                target="option",
                label="Highlighted option",
                section=QUESTION_SECTION_ID,
                preview="Other…",
                disabled_reason="Other answer is typed, not copyable",
            )
        )
    else:
        label = snapshot.highlighted_label
        desc = snapshot.highlighted_description or ""
        display = f"{label} — {desc}" if desc else label
        rows.append(
            CopyAsRow(
                key="o",
                key_display="o",
                target=f"option:{label}",
                label="Highlighted option",
                section=QUESTION_SECTION_ID,
                value=display,
                preview=truncate_preview_text(display),
            )
        )

    qa_preview = f"Markdown · {snapshot.total_questions} question"
    if snapshot.total_questions != 1:
        qa_preview += "s"
    qa_preview += " · current picks"
    rows.append(
        CopyAsRow(
            key="y",
            key_display="y",
            target="qa",
            label="Questions & answers",
            section=QUESTION_SECTION_ID,
            value=snapshot.qa_value,
            preview=qa_preview,
        )
    )

    label_width = max((len(row.label) for row in rows), default=0)

    initial = first_uncopied_snippet_key(snippet_keys, items, copied) or "y"

    return CopyAsContext(
        group="question",
        subtitle=_subtitle(snapshot),
        unknown_context="question",
        rows=tuple(rows),
        title="Copy from question",
        sections=(
            CopyAsSection(id=SNIPPETS_SECTION_ID, title="SNIPPETS", dim=True),
            CopyAsSection(
                id=FOUND_IN_TEXT_SECTION_ID,
                title="FOUND IN TEXT",
                dim=True,
            ),
            CopyAsSection(id=QUESTION_SECTION_ID, title="QUESTION", dim=True),
        ),
        footer=copy_panel_footer(all_item_keys, total),
        unknown_key_message=unknown_copy_key_message(
            all_item_keys, ("a", "t", "o", "y") if total >= 2 else ("t", "o", "y")
        ),
        initial_row_key=initial,
        key_width=3,
        label_width=label_width or None,
        preview_pane=True,
        show_marker_gutter=True,
    )


def toast_label_for_target(
    target: str,
    snapshot: QuestionCopySnapshot,
    row: CopyAsRow | None = None,
) -> str:
    """Return the clipboard toast label for a dismissed copy row."""
    if target.startswith(_SNIPPET_TARGET_PREFIX):
        text = target[len(_SNIPPET_TARGET_PREFIX) :]
        for item in snapshot.items:
            if item.text == text:
                return snippet_toast_label(item)
        if row is not None:
            return row.label or row.preview
        return "snippet"
    if target == ALL_SNIPPETS_TARGET:
        return f"{len(snapshot.items)} snippets"
    if target == "question":
        return "question text"
    if target.startswith("option:"):
        return f'option "{target[len("option:") :]}"'
    if target == "option":
        return "highlighted option"
    if target == "qa":
        return "questions & answers"
    if row is not None:
        return row.label or row.preview or target
    return target


__all__ = [
    "ALL_SNIPPETS_KEY",
    "ALL_SNIPPETS_TARGET",
    "FOUND_IN_TEXT_SECTION_ID",
    "QUESTION_SECTION_ID",
    "RESERVED_PANEL_KEYS",
    "SNIPPETS_SECTION_ID",
    "SNIPPET_KEY_POOL",
    "QuestionCopySnapshot",
    "allocate_copy_keys",
    "build_all_snippets_copy_rows",
    "build_detected_copy_rows",
    "build_question_copy_context",
    "build_snippet_copy_rows",
    "build_unavailable_copy_rows",
    "copy_panel_footer",
    "first_line_summary",
    "first_uncopied_snippet_key",
    "marked_text_for_target",
    "snippet_toast_label",
    "toast_label_for_target",
    "truncate_preview_text",
    "unknown_copy_key_message",
]
