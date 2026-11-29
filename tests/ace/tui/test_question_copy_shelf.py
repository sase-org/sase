"""Pilot coverage for the question Copy shelf."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from textual.app import App
from textual.widgets import SelectionList, Static

from sase.ace.tui.actions.clipboard._delivery import CopyDeliveryOutcome
from sase.ace.tui.modals.question_copy_shelf import _QuestionCopyCard, QuestionCopyShelf
from sase.ace.tui.modals.user_question_modal import UserQuestionModal
from sase.ace.tui.widgets.single_line_vim_text_area import SingleLineVimTextArea


class _QuestionApp(App[None]):
    ENABLE_COMMAND_PALETTE = False

    def __init__(self, questions: list[dict[str, Any]], **kwargs: Any) -> None:
        super().__init__()
        self._questions = questions
        self._modal_kwargs = kwargs

    def on_mount(self) -> None:
        self.push_screen(UserQuestionModal(self._questions, **self._modal_kwargs))


def _chrome_plain(value: object) -> str:
    return getattr(value, "plain", str(value))


def _questions_two_snippets() -> list[dict[str, Any]]:
    return [
        {
            "header": "Mac GUI",
            "question": "Paste /tmp/a and the command. What did you do?",
            "options": [{"label": "Done"}],
            "copy": [
                {"text": "/tmp/a", "label": ".sase"},
                {"text": "echo hi", "label": "Cmd"},
            ],
        }
    ]


def _patch_delivery(
    monkeypatch: pytest.MonkeyPatch,
    *,
    outcome: CopyDeliveryOutcome = CopyDeliveryOutcome.VERIFIED,
    copied: list[str] | None = None,
) -> list[str]:
    captured = copied if copied is not None else []

    def _fake_schedule(
        owner: object,
        value: Any,
        *,
        copied_label: Any,
        task_name: str,
        ordered: bool = False,
    ) -> Any:
        del owner, copied_label, task_name, ordered
        captured.append(value)

        async def _done() -> CopyDeliveryOutcome:
            return outcome

        return asyncio.ensure_future(_done())

    monkeypatch.setattr(
        "sase.ace.tui.modals.user_question_modal_copying.schedule_copy_delivery",
        _fake_schedule,
    )
    return captured


async def test_shelf_lists_every_declared_snippet_with_keys() -> None:
    app = _QuestionApp(_questions_two_snippets())
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        modal = app.screen_stack[-1]
        assert isinstance(modal, UserQuestionModal)
        shelf = modal.query_one("#user-question-copy-shelf", QuestionCopyShelf)
        cards = list(shelf.query(_QuestionCopyCard))
        assert [card.item_index for card in cards] == [0, 1]
        assert [card.item_text for card in cards] == ["/tmp/a", "echo hi"]
        pills = [
            card.query_one(".question-copy-pill", Static).content for card in cards
        ]
        assert "1" in str(pills[0])
        assert "2" in str(pills[1])


async def test_shelf_hidden_when_question_has_no_snippets() -> None:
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
        assert list(shelf.query(_QuestionCopyCard)) == []


async def test_unavailable_only_row(monkeypatch: pytest.MonkeyPatch) -> None:
    from sase.core.question_copy_facade import QuestionCopyDisplay

    monkeypatch.setattr(
        "sase.ace.tui.modals.user_question_modal_copying.display_question_copy_items",
        lambda _question: QuestionCopyDisplay(items=(), unavailable=2),
    )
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
        assert shelf.display is True
        warning = shelf.query_one(".question-copy-unavailable", Static)
        assert "2 snippets unavailable" in warning.visual.plain
        assert list(shelf.query(_QuestionCopyCard)) == []
        assert "2 unavailable" in _chrome_plain(shelf.border_subtitle)


async def test_digit_key_copies_marks_flashes_and_updates_subtitle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _patch_delivery(monkeypatch)
    app = _QuestionApp(_questions_two_snippets())
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        modal = app.screen_stack[-1]
        assert isinstance(modal, UserQuestionModal)
        await pilot.press("1")
        await pilot.pause()
        await pilot.pause()
        assert captured == ["/tmp/a"]
        shelf = modal.query_one("#user-question-copy-shelf", QuestionCopyShelf)
        assert "1/2 copied" in _chrome_plain(shelf.border_subtitle)
        card = next(
            c for c in shelf.query(_QuestionCopyCard) if c.item_text == "/tmp/a"
        )
        assert "-copied" in card.classes
        assert "-flash" in card.classes


async def test_click_copies_and_returns_focus_to_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _patch_delivery(monkeypatch)
    app = _QuestionApp(_questions_two_snippets())
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        modal = app.screen_stack[-1]
        assert isinstance(modal, UserQuestionModal)
        shelf = modal.query_one("#user-question-copy-shelf", QuestionCopyShelf)
        card = list(shelf.query(_QuestionCopyCard))[1]
        await pilot.click(card)
        await pilot.pause()
        await pilot.pause()
        assert captured == ["echo hi"]
        assert isinstance(app.focused, SelectionList)
        assert app.focused.id == "user-question-options"


async def test_digit_with_no_snippet_does_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _patch_delivery(monkeypatch)
    app = _QuestionApp(_questions_two_snippets())
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("3")
        await pilot.pause()
        assert captured == []


async def test_digit_in_other_input_types_and_copies_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _patch_delivery(monkeypatch)
    app = _QuestionApp(_questions_two_snippets())
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        modal = app.screen_stack[-1]
        assert isinstance(modal, UserQuestionModal)
        modal._input_mode = "other"
        other = modal.query_one("#user-question-other-input", SingleLineVimTextArea)
        other.remove_class("hidden")
        other.focus()
        await pilot.pause()
        await pilot.press("1")
        await pilot.pause()
        assert "1" in other.text
        assert captured == []


async def test_copy_mode_blocks_digit_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _patch_delivery(monkeypatch)
    app = _QuestionApp(_questions_two_snippets())
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app._copy_mode_active = True  # type: ignore[attr-defined]
        await pilot.press("1")
        await pilot.pause()
        assert captured == []


async def test_failed_delivery_neither_marks_nor_flashes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_delivery(monkeypatch, outcome=CopyDeliveryOutcome.FAILED)
    app = _QuestionApp(_questions_two_snippets())
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        modal = app.screen_stack[-1]
        assert isinstance(modal, UserQuestionModal)
        await pilot.press("1")
        await pilot.pause()
        await pilot.pause()
        assert modal._question_copied_texts() == set()
        shelf = modal.query_one("#user-question-copy-shelf", QuestionCopyShelf)
        card = next(
            c for c in shelf.query(_QuestionCopyCard) if c.item_text == "/tmp/a"
        )
        assert "-copied" not in card.classes
        assert "-flash" not in card.classes


async def test_fast_np_rebuilds_shelf_without_errors() -> None:
    questions = [
        {
            "header": "A",
            "question": "Q1?",
            "options": [{"label": "X"}],
            "copy": [{"text": "/tmp/a"}],
        },
        {
            "header": "B",
            "question": "Q2?",
            "options": [{"label": "Y"}],
            "copy": [{"text": "/tmp/b", "label": "B"}, {"text": "/tmp/c"}],
        },
    ]
    app = _QuestionApp(questions)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        modal = app.screen_stack[-1]
        assert isinstance(modal, UserQuestionModal)
        await pilot.press("n")
        await pilot.pause()
        await pilot.press("p")
        await pilot.pause()
        await pilot.press("n")
        await pilot.pause()
        assert modal._current_idx == 1
        shelf = modal.query_one("#user-question-copy-shelf", QuestionCopyShelf)
        cards = list(shelf.query(_QuestionCopyCard))
        assert [card.item_text for card in cards] == ["/tmp/b", "/tmp/c"]
        assert app._exception is None


async def test_unchanged_signature_only_toggles_classes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_delivery(monkeypatch)
    app = _QuestionApp(_questions_two_snippets())
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        modal = app.screen_stack[-1]
        assert isinstance(modal, UserQuestionModal)
        shelf = modal.query_one("#user-question-copy-shelf", QuestionCopyShelf)
        card = list(shelf.query(_QuestionCopyCard))[0]
        identity = id(card)
        await pilot.press("1")
        await pilot.pause()
        await pilot.pause()
        same = list(shelf.query(_QuestionCopyCard))[0]
        assert id(same) == identity
        assert "-copied" in same.classes
