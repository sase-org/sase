"""Pure row, key, and cue coverage for the gate copy panel."""

from __future__ import annotations

from sase.ace.tui.modals.gate_copy_items import (
    GATE_VALUE_KEY_POOL,
    GateCopySnapshot,
    build_gate_copy_context,
    build_gate_copy_cue,
    gate_copy_toast_label,
)
from sase.ace.tui.modals.question_copy_items import SNIPPET_KEY_POOL
from sase.core.question_copy_facade import QuestionCopyCandidate

from ._gate_copy_helpers import MAC_GATE_COMMAND, MAC_GATE_NOTES, found_in


def _snapshot(
    *,
    notes_text: str = "Run it.",
    found: tuple[QuestionCopyCandidate, ...] = (),
    preview_text: str | None = None,
    preview_blocked: str | None = None,
    copied: frozenset[str] = frozenset(),
) -> GateCopySnapshot:
    return GateCopySnapshot(
        headline="Deploy?",
        notes_text=notes_text,
        found=found,
        preview_name=None if preview_text is None else "release.md",
        preview_text=preview_text,
        preview_blocked=preview_blocked,
        copied_texts=copied,
    )


def _values(count: int) -> tuple[QuestionCopyCandidate, ...]:
    return tuple(QuestionCopyCandidate(f"value-{n}", "code") for n in range(count))


def test_screenshot_gate_finds_its_commands_in_reading_order() -> None:
    assert [item.text for item in found_in(MAC_GATE_NOTES)] == [
        "claude auth status",
        "claude auth login",
        MAC_GATE_COMMAND,
        "sase tui",
        "sase agent list -a",
    ]


def test_gate_value_keys_leave_p_to_the_preview_and_keep_it_for_questions() -> None:
    assert "p" in SNIPPET_KEY_POOL
    assert GATE_VALUE_KEY_POOL == tuple(k for k in SNIPPET_KEY_POOL if k != "p")

    count = len(GATE_VALUE_KEY_POOL) + 1
    context = build_gate_copy_context(
        _snapshot(found=_values(count), preview_text="# Release\n")
    )
    keys = [row.key for row in context.rows]
    assert keys[:10] == list("1234567890")
    assert keys[count - 1] == ""
    assert keys[-2:] == ["t", "p"]
    assert keys.count("p") == 1


def test_panel_starts_on_the_notes_and_never_on_a_found_value() -> None:
    found = _values(2)
    for copied in (frozenset[str](), frozenset({"value-0"})):
        context = build_gate_copy_context(_snapshot(found=found, copied=copied))
        assert context.initial_row_key == "t"
    assert context.subtitle == "Deploy? · 2 found, 1 copied"
    assert [row.marker for row in context.rows] == ["✓", None, None]


def test_notes_and_preview_rows_copy_exact_text() -> None:
    notes = "first `a`\n\n  second\t[bold]"
    preview = "# Release\r\n\n`x`  \n"
    context = build_gate_copy_context(_snapshot(notes_text=notes, preview_text=preview))
    values = {row.key: row.value for row in context.rows}
    assert values == {"t": notes, "p": preview}


def test_blocked_preview_is_disabled_and_carries_no_partial_text() -> None:
    context = build_gate_copy_context(
        _snapshot(preview_text="partial", preview_blocked="Only part is shown")
    )
    row = next(row for row in context.rows if row.key == "p")
    assert row.disabled_reason == "Only part is shown"
    assert row.preview == "Only part is shown"
    assert row.value is None


def test_gate_without_notes_starts_on_its_preview() -> None:
    context = build_gate_copy_context(_snapshot(notes_text="", preview_text="# Doc\n"))
    notes_row = next(row for row in context.rows if row.key == "t")
    assert notes_row.disabled_reason == "This gate has no notes to copy"
    assert context.initial_row_key == "p"
    assert build_gate_copy_context(_snapshot(notes_text="")).initial_row_key is None


def test_unknown_key_toast_lists_only_keys_the_gate_panel_has() -> None:
    context = build_gate_copy_context(_snapshot(found=_values(2)))
    assert context.unknown_key_message == "Unknown copy key — use 1, 2, t"
    with_preview = build_gate_copy_context(_snapshot(preview_text="# Doc\n"))
    assert with_preview.unknown_key_message == "Unknown copy key — use t, p"


def test_toast_labels_name_what_was_copied() -> None:
    snapshot = _snapshot(found=_values(1), preview_text="# Doc\n")
    rows = {row.key: row for row in build_gate_copy_context(snapshot).rows}
    assert gate_copy_toast_label(rows["1"], snapshot) == "value-0"
    assert gate_copy_toast_label(rows["t"], snapshot) == "gate notes"
    assert gate_copy_toast_label(rows["p"], snapshot) == "release.md"


def test_cue_drops_the_key_hint_when_the_reviewer_owns_y() -> None:
    assert build_gate_copy_cue(5, "y").plain == "Copy · 5 found · y"
    assert build_gate_copy_cue(1, None).plain == "Copy · 1 found"
