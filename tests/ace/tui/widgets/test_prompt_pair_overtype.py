"""Coverage for owned closer overtyping and fallback pair heuristics."""

from __future__ import annotations

import pytest
from textual.app import App, ComposeResult

from sase.ace.tui.widgets._paired_text_editing import (
    TextEdit,
    live_auto_closed_pairs,
    plan_auto_closed_overtype,
    plan_pair_close_skip,
    plan_pair_insert,
    track_auto_closed_pair,
)
from sase.ace.tui.widgets.prompt_input_bar import PromptInputBar
from sase.ace.tui.widgets.prompt_text_area import PromptTextArea


class PairOvertypeTestApp(App[None]):
    """Minimal app that hosts the prompt composer in feedback mode."""

    ENABLE_COMMAND_PALETTE = False

    def compose(self) -> ComposeResult:
        yield PromptInputBar(mode="feedback")


def _apply(text: str, edit: TextEdit) -> str:
    return text[: edit.start] + edit.text + text[edit.end :]


def _with_cursor(source: str) -> tuple[str, int]:
    offset = source.index("|")
    return source[:offset] + source[offset + 1 :], offset


def test_auto_closed_pin_overtype_after_backslash() -> None:
    edit = plan_pair_insert("", 0, "`")
    assert edit is not None
    text = _apply("", edit)
    pin = track_auto_closed_pair(text, edit)

    # A backslash inside the code span does not alter the text around its pair.
    text = text[:1] + "\\" + text[1:]
    assert live_auto_closed_pairs(text, (pin,)) == (pin,)
    assert plan_auto_closed_overtype(text, 2, "`", (pin,)) == TextEdit(
        start=2, end=2, text="", cursor=3
    )


def test_auto_closed_pin_survives_typing_inside_pair() -> None:
    edit = plan_pair_insert("", 0, "(")
    assert edit is not None
    text = _apply("", edit)
    pin = track_auto_closed_pair(text, edit)

    text = text[:1] + "content" + text[1:]
    assert live_auto_closed_pairs(text, (pin,)) == (pin,)


@pytest.mark.parametrize("changed", ["x``", "``x"])
def test_auto_closed_pin_dies_when_text_outside_pair_changes(changed: str) -> None:
    edit = plan_pair_insert("", 0, "`")
    assert edit is not None
    pin = track_auto_closed_pair(_apply("", edit), edit)

    assert live_auto_closed_pairs(changed, (pin,)) == ()


def test_auto_closed_pin_survives_cursor_excursion_without_text_change() -> None:
    edit = plan_pair_insert("", 0, "`")
    assert edit is not None
    text = _apply("", edit)
    pin = track_auto_closed_pair(text, edit)

    # Cursor position is deliberately absent from the pin-liveness check.
    for _offset in (0, 2, 1):
        assert live_auto_closed_pairs(text, (pin,)) == (pin,)


def test_auto_closed_pin_rejects_wrong_character() -> None:
    edit = plan_pair_insert("", 0, "`")
    assert edit is not None
    text = _apply("", edit)
    pin = track_auto_closed_pair(text, edit)

    assert plan_auto_closed_overtype(text, 1, "'", (pin,)) is None


def test_nested_auto_closed_pins_overtype_inner_then_outer_closer() -> None:
    paren_edit = plan_pair_insert("", 0, "(")
    assert paren_edit is not None
    text = _apply("", paren_edit)
    paren_pin = track_auto_closed_pair(text, paren_edit)

    tick_edit = plan_pair_insert(text, 1, "`")
    assert tick_edit is not None
    text = _apply(text, tick_edit)
    tick_pin = track_auto_closed_pair(text, tick_edit)
    text = text[:2] + "x" + text[2:]
    pins = live_auto_closed_pairs(text, (paren_pin, tick_pin))
    assert len(pins) == 2

    assert plan_auto_closed_overtype(text, 3, "`", pins) == TextEdit(
        start=3, end=3, text="", cursor=4
    )
    assert plan_auto_closed_overtype(text, 4, ")", pins) == TextEdit(
        start=4, end=4, text="", cursor=5
    )


def test_backtick_fallback_closes_code_span_after_backslash() -> None:
    text, offset = _with_cursor(r"`\|`")
    assert plan_pair_close_skip(text, offset, "`") == TextEdit(
        start=offset, end=offset, text="", cursor=offset + 1
    )


def test_backtick_fallback_keeps_earlier_same_line_span_balanced() -> None:
    text, offset = _with_cursor(r"`\` and `x|`")
    assert plan_pair_close_skip(text, offset, "`") == TextEdit(
        start=offset, end=offset, text="", cursor=offset + 1
    )


@pytest.mark.parametrize(
    "source",
    ["'first\n'open|'", "`first\n`open|`"],
)
def test_quote_fallback_ignores_parity_from_earlier_lines(source: str) -> None:
    text, offset = _with_cursor(source)
    char = text[offset]
    assert plan_pair_close_skip(text, offset, char) == TextEdit(
        start=offset, end=offset, text="", cursor=offset + 1
    )


def test_backtick_fallback_requires_matching_run_length() -> None:
    text, offset = _with_cursor(r"`x|```")
    assert plan_pair_close_skip(text, offset, "`") is None


def test_apostrophe_fallback_ignores_contraction() -> None:
    text, offset = _with_cursor("we can't use 'x|'")
    assert plan_pair_close_skip(text, offset, "'") == TextEdit(
        start=offset, end=offset, text="", cursor=offset + 1
    )


def test_bracket_fallback_clamps_stray_closer_depth() -> None:
    text, offset = _with_cursor("1) first\nsee (x|)")
    assert plan_pair_close_skip(text, offset, ")") == TextEdit(
        start=offset, end=offset, text="", cursor=offset + 1
    )
    assert plan_pair_close_skip(")", 0, ")") is None


def test_repeated_backtick_stays_literal_for_fence_progression() -> None:
    assert plan_pair_insert("``", 2, "`") is None


async def test_recorded_backtick_sequence_has_no_orphan_closer() -> None:
    app = PairOvertypeTestApp()
    async with app.run_test() as pilot:
        ta = app.query_one(PromptTextArea)
        third_line = r"I recently started making it so the `\` and `.` capture aliases expand to `@` and `#`,"
        ta.load_text(f"First line\nSecond line\n{third_line}\nI started using ")
        ta.cursor_location = (3, len("I started using "))

        await pilot.press("`", "\\", "`", "space", "f", "o", "r")

        lines = ta.text.splitlines()
        assert lines[3].endswith(r"`\` for")
        assert ta.cursor_location == (3, len(lines[3]))


async def test_contraction_on_an_earlier_line_does_not_poison_quotes() -> None:
    app = PairOvertypeTestApp()
    async with app.run_test() as pilot:
        ta = app.query_one(PromptTextArea)
        ta.load_text("we can't do it\nuse ")
        ta.cursor_location = (1, len("use "))

        await pilot.press("'", "x", "'")

        assert ta.text.splitlines()[1] == "use 'x'"


async def test_ordered_list_marker_does_not_poison_parentheses() -> None:
    app = PairOvertypeTestApp()
    async with app.run_test() as pilot:
        ta = app.query_one(PromptTextArea)
        ta.load_text("1) first\nsee ")
        ta.cursor_location = (1, len("see "))

        await pilot.press("(", "x", ")")

        assert ta.text.splitlines()[1] == "see (x)"


async def test_load_text_invalidates_stale_auto_closed_pin() -> None:
    app = PairOvertypeTestApp()
    async with app.run_test() as pilot:
        ta = app.query_one(PromptTextArea)
        await pilot.press("`")
        assert ta.text == "``"

        ta.load_text("x`")
        ta.cursor_location = (0, 1)
        await pilot.press("`")

        # The fallback heuristic sees a literal backtick after a word character.
        assert ta.text == "x``"
        assert ta.cursor_location == (0, 2)


async def test_auto_closed_pin_survives_insert_mode_excursion() -> None:
    app = PairOvertypeTestApp()
    async with app.run_test() as pilot:
        ta = app.query_one(PromptTextArea)
        ta.load_text("` earlier use ")
        ta.cursor_location = (0, len("` earlier use "))
        await pilot.press("`", "x", "escape", "h", "l", "i", "`")

        assert ta.text == "` earlier use `x`"
        assert ta.cursor_location == (0, len(ta.text))
