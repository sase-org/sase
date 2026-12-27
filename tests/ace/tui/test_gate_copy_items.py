"""Pure row, key, and cue coverage for the gate copy panel."""

from __future__ import annotations

from sase.ace.tui.modals.gate_copy_items import (
    GATE_VALUE_KEY_POOL,
    GateCopySnapshot,
    build_gate_copy_context,
    build_gate_copy_cue,
    gate_copied_texts,
    gate_copy_toast_label,
)
from sase.ace.tui.modals.question_copy_items import SNIPPET_KEY_POOL
from sase.core.question_copy_facade import QuestionCopyCandidate, QuestionCopyItem

from ._gate_copy_helpers import MAC_GATE_COMMAND, MAC_GATE_NOTES, found_in


def _snapshot(
    *,
    notes_text: str = "Run it.",
    snippets: tuple[QuestionCopyItem, ...] = (),
    unavailable: int = 0,
    found: tuple[QuestionCopyCandidate, ...] = (),
    preview_text: str | None = None,
    preview_blocked: str | None = None,
    copied: frozenset[str] = frozenset(),
) -> GateCopySnapshot:
    return GateCopySnapshot(
        headline="Deploy?",
        notes_text=notes_text,
        snippets=snippets,
        unavailable=unavailable,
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
    assert _cue("y", found=5) == "Copy · 5 found · y"
    assert _cue(None, found=1) == "Copy · 1 found"


def test_cue_counts_snippets_before_found_values_and_hides_when_empty() -> None:
    assert _cue("y", snippets=2, found=3) == "Copy · 2 snippets · 3 found · y"
    assert _cue("y", snippets=1) == "Copy · 1 snippet · y"
    assert _cue("y", snippets=1, unavailable=2) == (
        "Copy · 1 snippet · 2 unavailable · y"
    )
    assert _cue("y") is None


def _cue(key: str | None, **counts: int) -> str | None:
    cue = build_gate_copy_cue(key, **counts)
    return None if cue is None else cue.plain


_SNIPPETS = (
    QuestionCopyItem("claude auth status", "Check sign-in"),
    QuestionCopyItem("line one\nline two"),
)


def test_declared_rows_come_first_and_found_values_take_the_next_keys() -> None:
    context = build_gate_copy_context(
        _snapshot(snippets=_SNIPPETS, found=_values(2), preview_text="# Doc\n")
    )
    assert [(row.key, row.section, row.label) for row in context.rows] == [
        ("1", "snippets", "Check sign-in"),
        ("2", "snippets", ""),
        ("3", "found-in-text", ""),
        ("4", "found-in-text", ""),
        ("a", "snippets", "All 2 snippets"),
        ("t", "gate", "Notes"),
        ("p", "gate", "Preview"),
    ]
    values = {row.key: row.value for row in context.rows}
    assert values["1"] == "claude auth status"
    assert values["2"] == "line one\nline two"
    assert values["a"] == "claude auth status\nline one\nline two"
    assert [section.title for section in context.sections] == [
        "SNIPPETS",
        "FOUND IN NOTES",
        "GATE",
    ]
    assert context.subtitle == "Deploy? · 2 snippets, 2 found"
    assert context.footer is not None and " · a all · " in context.footer
    assert context.unknown_key_message == "Unknown copy key — use 1, 2, 3, 4, a, t, p"


def test_one_snippet_has_no_copy_all_row() -> None:
    context = build_gate_copy_context(_snapshot(snippets=_SNIPPETS[:1]))
    assert [row.key for row in context.rows] == ["1", "t"]
    assert context.footer is not None and "a all" not in context.footer


def test_panel_starts_on_the_first_uncopied_snippet_then_on_the_notes() -> None:
    first, second = (item.text for item in _SNIPPETS)
    for copied, initial in (
        (frozenset[str](), "1"),
        (frozenset({first}), "2"),
        (frozenset({second}), "1"),
        (frozenset({first, second}), "t"),
    ):
        context = build_gate_copy_context(
            _snapshot(snippets=_SNIPPETS, found=_values(1), copied=copied)
        )
        assert context.initial_row_key == initial


def test_malformed_entries_are_one_disabled_row_with_no_value() -> None:
    context = build_gate_copy_context(_snapshot(unavailable=2))
    [row] = [row for row in context.rows if row.section == "snippets"]
    assert row.label == "2 snippets unavailable"
    assert row.disabled_reason is not None
    assert row.value is None
    assert context.initial_row_key == "t"


def test_copying_snippets_checks_off_exactly_what_was_copied() -> None:
    snapshot = _snapshot(snippets=_SNIPPETS, found=_values(1))
    rows = {row.key: row for row in build_gate_copy_context(snapshot).rows}
    assert gate_copied_texts(rows["1"], snapshot) == {"claude auth status"}
    assert gate_copied_texts(rows["3"], snapshot) == {"value-0"}
    assert gate_copied_texts(rows["a"], snapshot) == {i.text for i in _SNIPPETS}
    assert gate_copied_texts(rows["t"], snapshot) == set()
    assert gate_copy_toast_label(rows["1"], snapshot) == "Check sign-in"
    assert gate_copy_toast_label(rows["2"], snapshot) == "line one"
    assert gate_copy_toast_label(rows["a"], snapshot) == "2 snippets"
