"""Discoverability cues on the question pane (chips, code styling, shelf helpers)."""

from __future__ import annotations

from typing import Any

from textual.app import App
from textual.content import Content
from textual.widgets import Static

from sase.ace.tui.modals.question_copy_shelf import _QuestionCopyCard, QuestionCopyShelf
from sase.ace.tui.modals.question_pane_cues import (
    SHELF_DIRECT_KEYS,
    build_question_prose_text,
    build_shelf_progress,
    build_shelf_title,
    pane_keys_for_items,
    shelf_is_stacked,
    shelf_pill_text,
    shelf_value_display,
)
from sase.ace.tui.modals.user_question_modal import UserQuestionModal
from sase.core.question_copy_facade import QuestionCopyItem

_UNCOPIED_CHIP = "bold $text on #00D7AF 20%"
_COPIED_CHIP = "$text-success on $success-muted"
_INLINE_CODE = "$text on $foreground 8%"
_BACKTICK = "$foreground-disabled"
_FENCE = "$foreground-disabled"


def _style_at(content: Content, index: int) -> str:
    covering = [
        str(span.style) for span in content.spans if span.start <= index < span.end
    ]
    return covering[-1] if covering else ""


def _progress_plain(total: int, copied: int, unavailable: int) -> str:
    progress = build_shelf_progress(total, copied, unavailable)
    if isinstance(progress, Content):
        return progress.plain
    return str(progress)


def _chrome_plain(value: object) -> str:
    if isinstance(value, Content):
        return value.plain
    return str(value)


def test_prose_plain_equals_question_and_markup_is_literal() -> None:
    question = "Run [bold]x against [/] now"
    items = (QuestionCopyItem(text="[bold]x"), QuestionCopyItem(text="[/]"))
    text = build_question_prose_text(question, items, frozenset())
    assert text.plain == question
    assert _style_at(text, question.index("[bold]")) == _UNCOPIED_CHIP
    assert _style_at(text, question.index("[/]")) == _UNCOPIED_CHIP


def test_prose_longest_first_wins_overlaps() -> None:
    question = "paste /Users/bbugyi/.sase here"
    items = (
        QuestionCopyItem(text="/Users/bbugyi"),
        QuestionCopyItem(text="/Users/bbugyi/.sase", label=".sase"),
    )
    text = build_question_prose_text(question, items, frozenset())
    assert text.plain == question
    chip_spans = [span for span in text.spans if str(span.style) == _UNCOPIED_CHIP]
    assert len(chip_spans) == 1
    span = chip_spans[0]
    assert question[span.start : span.end] == "/Users/bbugyi/.sase"


def test_prose_marks_every_occurrence_and_copied_turns_green() -> None:
    question = "a /tmp/x b /tmp/x c"
    items = (QuestionCopyItem(text="/tmp/x"),)
    text = build_question_prose_text(question, items, frozenset())
    assert _style_at(text, question.index("/tmp/x")) == _UNCOPIED_CHIP
    copied = build_question_prose_text(question, items, frozenset({"/tmp/x"}))
    assert _style_at(copied, question.index("/tmp/x")) == _COPIED_CHIP
    assert _style_at(copied, question.rindex("/tmp/x")) == _COPIED_CHIP


def test_prose_without_items_has_no_chip_spans() -> None:
    text = build_question_prose_text("plain?", (), frozenset({"x"}))
    assert text.plain == "plain?"
    assert text.spans == []


def test_prose_styles_inline_code_and_backticks() -> None:
    question = "Run `roost on 5m` now"
    text = build_question_prose_text(question, (), frozenset())
    assert text.plain == question
    assert _style_at(text, question.index("`")) == _BACKTICK
    assert _style_at(text, question.index("roost")) == _INLINE_CODE
    assert _style_at(text, question.rindex("`")) == _BACKTICK


def test_chip_wins_inside_backticks() -> None:
    question = "Run `roost on 5m` now"
    items = (QuestionCopyItem(text="roost on 5m"),)
    text = build_question_prose_text(question, items, frozenset())
    assert text.plain == question
    assert _style_at(text, question.index("roost")) == _UNCOPIED_CHIP
    assert _style_at(text, question.index("`")) == _BACKTICK


def test_unbalanced_backticks_produce_no_code_spans() -> None:
    question = "Run `roost on 5m now"
    text = build_question_prose_text(question, (), frozenset())
    assert text.plain == question
    assert text.spans == []


def test_empty_backticks_are_unstyled() -> None:
    question = "empty `` ticks"
    text = build_question_prose_text(question, (), frozenset())
    assert text.plain == question
    assert text.spans == []


def test_fenced_block_dims_fence_lines_only() -> None:
    question = "See:\n```sh\necho hi\n```\ndone"
    text = build_question_prose_text(question, (), frozenset())
    assert text.plain == question
    assert _style_at(text, question.index("```sh")) == _FENCE
    assert _style_at(text, question.index("echo")) == ""
    assert _style_at(text, question.rindex("```")) == _FENCE


def test_shelf_progress_states() -> None:
    assert _progress_plain(8, 0, 0) == "0/8 copied"
    assert _progress_plain(1, 0, 0) == "0/1 copied"
    assert _progress_plain(8, 3, 0) == "3/8 copied"
    done = build_shelf_progress(8, 8, 0)
    assert isinstance(done, Content)
    assert done.plain == "✓ all copied"
    assert _progress_plain(8, 3, 2) == "3/8 copied · 2 unavailable"
    assert _progress_plain(8, 8, 1) == "✓ all copied · 1 unavailable"
    assert _progress_plain(0, 0, 2) == "2 unavailable"
    assert build_shelf_progress(0, 0, 0) == ""


def test_shelf_title_drops_hint_when_narrow() -> None:
    wide = build_shelf_title(80, direct=True)
    assert wide.plain == "Copy · press a key or click"
    narrow = build_shelf_title(40, direct=True)
    assert narrow.plain == "Copy"


def test_pane_keys_match_panel_allocator() -> None:
    keys = pane_keys_for_items(3)
    assert keys == ("1", "2", "3")
    assert pane_keys_for_items(0) == ()


def test_shelf_pill_text_under_direct() -> None:
    assert SHELF_DIRECT_KEYS is True
    assert shelf_pill_text("1", True) == "1"
    assert shelf_pill_text("0", True) == "0"
    assert shelf_pill_text("b", True) == "yb"
    assert shelf_pill_text("1", False) == "y1"


def test_shelf_is_stacked_threshold() -> None:
    # stacked when content_width < pill + label + check(2) + 28
    assert shelf_is_stacked(42, 10, 3) is True
    assert shelf_is_stacked(43, 10, 3) is False
    assert shelf_is_stacked(32, 0, 3) is True
    assert shelf_is_stacked(33, 0, 3) is False


def test_shelf_value_display_caps_lines_chars_and_tabs() -> None:
    lines = "\n".join(f"line-{i}" for i in range(10))
    shown, note = shelf_value_display(lines)
    assert shown == "\n".join(f"line-{i}" for i in range(8))
    assert note == "⋯ +2 more lines"

    long = "x" * 700
    shown, note = shelf_value_display(long)
    assert shown == "x" * 640
    assert note == "⋯ +60 more chars"

    tabbed, note = shelf_value_display("a\tb")
    assert "\t" not in tabbed
    assert tabbed == "a\tb".expandtabs()
    assert note is None


class _QuestionApp(App[None]):
    ENABLE_COMMAND_PALETTE = False

    def __init__(self, questions: list[dict[str, Any]], **kwargs: Any) -> None:
        super().__init__()
        self._questions = questions
        self._modal_kwargs = kwargs

    def on_mount(self) -> None:
        self.push_screen(UserQuestionModal(self._questions, **self._modal_kwargs))


def _spotlight_questions() -> list[dict[str, Any]]:
    return [
        {
            "header": "Mac GUI",
            "question": (
                "Open chrome://settings/performance and paste each folder. "
                "What did you do?"
            ),
            "options": [{"label": "Done, both"}],
            "copy": [
                {"label": ".sase", "text": "/Users/bbugyi/.sase"},
                {
                    "label": "Chrome Memory Saver",
                    "text": "chrome://settings/performance",
                },
            ],
        }
    ]


async def test_modal_shows_chips_and_shelf_for_every_snippet() -> None:
    app = _QuestionApp(_spotlight_questions())
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        modal = app.screen_stack[-1]
        assert isinstance(modal, UserQuestionModal)
        shelf = modal.query_one("#user-question-copy-shelf", QuestionCopyShelf)
        assert shelf.display is True
        assert "0/2 copied" in _chrome_plain(shelf.border_subtitle)
        cards = list(shelf.query(_QuestionCopyCard))
        assert [card.item_text for card in cards] == [
            "/Users/bbugyi/.sase",
            "chrome://settings/performance",
        ]
        prose = modal.query_one("#user-question-text", Static)
        rendered = prose.visual
        assert rendered.plain == _spotlight_questions()[0]["question"]
        content = prose.content
        assert isinstance(content, Content)
        url_at = _spotlight_questions()[0]["question"].index("chrome://")
        assert _style_at(content, url_at) == _UNCOPIED_CHIP


async def test_modal_in_prose_still_lists_snippet_on_shelf() -> None:
    questions = [
        {
            "header": "H",
            "question": "Paste /tmp/a now",
            "options": [{"label": "Done"}],
            "copy": [{"text": "/tmp/a"}],
        }
    ]
    app = _QuestionApp(questions)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        modal = app.screen_stack[-1]
        assert isinstance(modal, UserQuestionModal)
        shelf = modal.query_one("#user-question-copy-shelf", QuestionCopyShelf)
        assert shelf.display is True
        cards = list(shelf.query(_QuestionCopyCard))
        assert [card.item_text for card in cards] == ["/tmp/a"]
        assert "0/1 copied" in _chrome_plain(shelf.border_subtitle)


async def test_modal_without_copy_hides_shelf() -> None:
    questions = [
        {
            "header": "H",
            "question": "What did you do?",
            "options": [{"label": "Done"}],
        }
    ]
    app = _QuestionApp(questions)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        modal = app.screen_stack[-1]
        assert isinstance(modal, UserQuestionModal)
        shelf = modal.query_one("#user-question-copy-shelf", QuestionCopyShelf)
        assert shelf.display is False
        prose = modal.query_one("#user-question-text", Static)
        rendered = prose.visual
        assert rendered.plain == "What did you do?"


async def test_mark_copied_updates_shelf_progress_and_chip() -> None:
    app = _QuestionApp(_spotlight_questions())
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        modal = app.screen_stack[-1]
        assert isinstance(modal, UserQuestionModal)
        url_at = _spotlight_questions()[0]["question"].index("chrome://")
        prose = modal.query_one("#user-question-text", Static)
        content = prose.content
        assert isinstance(content, Content)
        assert _style_at(content, url_at) == _UNCOPIED_CHIP
        modal._mark_copied({"chrome://settings/performance"})
        await pilot.pause()
        shelf = modal.query_one("#user-question-copy-shelf", QuestionCopyShelf)
        assert "1/2 copied" in _chrome_plain(shelf.border_subtitle)
        updated = prose.content
        assert isinstance(updated, Content)
        assert _style_at(updated, url_at) == _COPIED_CHIP
        cards = list(shelf.query(_QuestionCopyCard))
        chrome = next(
            card for card in cards if card.item_text == "chrome://settings/performance"
        )
        assert "-copied" in chrome.classes
