"""Widget tests for single-pane submit (g<enter>, consume, confirm paths).

Split from ``test_prompt_stack_submit_cancel``; shared helpers live in
``_prompt_stack_submit_cancel_shared`` and the original module re-exports these
tests so its import path keeps working.
"""

from __future__ import annotations

from sase.ace.tui.modals.prompt_submit_choice_modal import PromptSubmitChoiceModal
from sase.ace.tui.widgets.prompt_input_bar import PromptInputBar
from tests.ace.tui.widgets._prompt_stack_submit_cancel_shared import (
    submit_choice_rows,
)
from tests.ace.tui.widgets.prompt_stack_submit_cancel_test_support import CaptureApp

__all__ = [
    "test_consume_submitted_pane_noop_when_stack_replaced",
    "test_consume_submitted_pane_removes_origin_and_enters_insert",
    "test_ctrl_g_enter_submits_selected_pane_from_insert",
    "test_ctrl_shift_s_no_longer_submits_selected_pane",
    "test_enter_confirm_disabled_submits_single_pane_immediately",
    "test_enter_confirm_disabled_submits_stack_active_pane",
    "test_enter_on_empty_selected_pane_opens_submit_choice",
    "test_enter_on_single_pane_opens_choice_then_confirms",
    "test_g_enter_defers_pane_removal_until_consume",
    "test_g_enter_drains_stack_one_pane_at_a_time",
    "test_g_enter_on_single_pane_bar_submits_normally",
    "test_g_enter_reattaches_frontmatter_to_single_pane_submit",
    "test_g_enter_submits_selected_pane_and_keeps_bar",
]


async def test_g_enter_submits_selected_pane_and_keeps_bar() -> None:
    app = CaptureApp("first\n---\nsecond\n---\nthird")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        assert bar._stack.selected_index == 2  # bottom pane active

        await pilot.press("escape", "g", "enter")  # submit "third"
        await pilot.pause()
        await pilot.pause()

        assert len(app.submitted) == 1
        event = app.submitted[0]
        assert event.value == "third"
        assert event.keep_bar is True
        assert event.whole_stack is False
        assert event.origin is not None
        assert event.origin.consume_on_accept is True
        assert event.origin.item_ids == ("p2",)

        # Acceptance consumes the submitted pane; the bar stays mounted.
        assert bar.all_prompt_texts() == ["first", "second"]
        assert app.query(PromptInputBar)
        assert app.cancelled == []


async def test_ctrl_g_enter_submits_selected_pane_from_insert() -> None:
    app = CaptureApp("first\n---\nsecond\n---\nthird")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        assert bar._stack.selected_index == 2
        assert bar.active_text_area()._vim_mode == "insert"

        await pilot.press("ctrl+g", "enter")
        await pilot.pause()
        await pilot.pause()

        assert len(app.submitted) == 1
        event = app.submitted[0]
        assert event.value == "third"
        assert event.keep_bar is True
        assert event.whole_stack is False
        assert event.origin is not None
        assert event.origin.consume_on_accept is True
        assert bar.all_prompt_texts() == ["first", "second"]
        assert bar.active_text_area()._vim_mode == "insert"


async def test_g_enter_reattaches_frontmatter_to_single_pane_submit() -> None:
    # Prompt-level YAML frontmatter is held on the stack, not as a pane; a lone
    # pane submit must carry it so referenced local macros still resolve.
    app = CaptureApp("---\nmodel: opus\n---\nalpha\n---\nbeta")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        assert bar.all_prompt_texts() == ["alpha", "beta"]

        await pilot.press("escape", "g", "enter")  # submit bottom pane "beta"
        await pilot.pause()
        await pilot.pause()

        assert len(app.submitted) == 1
        event = app.submitted[0]
        assert event.value == "---\nmodel: opus\n---\nbeta"
        assert event.keep_bar is True
        # The remaining pane keeps the frontmatter for its own later submit.
        assert bar.current_prompt_text() == "---\nmodel: opus\n---\nalpha"


async def test_enter_on_empty_selected_pane_opens_submit_choice() -> None:
    app = CaptureApp("first\n---\nsecond")

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        # Add an empty bottom pane (NORMAL-mode ``g-``), then submit it.
        await pilot.press("escape")
        await pilot.press("g", "-")
        await pilot.pause()
        await pilot.pause()
        assert bar.all_prompt_texts() == ["first", "second", ""]

        await pilot.press("enter")  # empty selected pane
        await pilot.pause()

        # The chooser is stack-aware now, so it opens as long as any pane has
        # content. Choosing current keeps the old empty-pane drop behavior.
        assert app.submitted == []
        assert isinstance(app.screen, PromptSubmitChoiceModal)
        assert bar.all_prompt_texts() == ["first", "second", ""]

        await pilot.press("c")
        await pilot.pause()

        assert app.submitted == []
        assert bar.all_prompt_texts() == ["first", "second"]


async def test_enter_on_single_pane_opens_choice_then_confirms() -> None:
    app = CaptureApp("only one")

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()

        await pilot.press("enter")
        await pilot.pause()

        assert isinstance(app.screen, PromptSubmitChoiceModal)
        assert app.submitted == []
        assert submit_choice_rows(app.screen) == [
            ("  enter/s   Launch agent\n      Start one agent with this prompt."),
            "  enter/s launch · esc/q cancel",
        ]

        await pilot.press("enter")
        await pilot.pause()

        assert len(app.submitted) == 1
        event = app.submitted[0]
        assert event.value == "only one"
        assert event.keep_bar is False
        assert event.whole_stack is False


async def test_enter_confirm_disabled_submits_single_pane_immediately() -> None:
    app = CaptureApp("only one", confirm_on_enter=False)

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()

        await pilot.press("enter")
        await pilot.pause()

        assert not isinstance(app.screen, PromptSubmitChoiceModal)
        assert [event.value for event in app.submitted] == ["only one"]


async def test_enter_confirm_disabled_submits_stack_active_pane() -> None:
    app = CaptureApp("first\n---\nsecond", confirm_on_enter=False)

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)

        await pilot.press("enter")
        await pilot.pause()
        await pilot.pause()

        assert [event.value for event in app.submitted] == ["second"]
        assert app.submitted[0].keep_bar is True
        assert bar.all_prompt_texts() == ["first"]


async def test_g_enter_drains_stack_one_pane_at_a_time() -> None:
    app = CaptureApp("first\n---\nsecond")

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)

        await pilot.press("escape", "g", "enter")  # submit "second", keep bar
        await pilot.pause()
        await pilot.pause()
        assert bar.all_prompt_texts() == ["first"]

        await pilot.press("escape", "g", "enter")  # final pane -> whole-bar submit
        await pilot.pause()

        assert [e.value for e in app.submitted] == ["second", "first"]
        assert [e.keep_bar for e in app.submitted] == [True, False]


async def test_g_enter_on_single_pane_bar_submits_normally() -> None:
    app = CaptureApp("solo")

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()

        await pilot.press("escape", "g", "enter")
        await pilot.pause()

        assert len(app.submitted) == 1
        assert app.submitted[0].value == "solo"
        assert app.submitted[0].keep_bar is False
        assert app.submitted[0].origin is not None
        assert app.submitted[0].origin.consume_on_accept is False
        assert app.submitted[0].origin.item_ids == ("p0",)


async def test_g_enter_defers_pane_removal_until_consume() -> None:
    app = CaptureApp(
        "---\nmodel: opus\n---\nfirst\n---\n<x> third",
        consume_submitted_pane=False,
    )

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        original_texts = bar.all_prompt_texts()
        original_ids = tuple(item.item_id for item in bar._stack.items)
        original_selection = bar._stack.selected_index
        original_frontmatter = bar.current_frontmatter()
        stack_identity = bar._stack

        await pilot.press("escape", "g", "enter")
        await pilot.pause()
        await pilot.pause()

        assert len(app.submitted) == 1
        event = app.submitted[0]
        assert event.value == "---\nmodel: opus\n---\n<x> third"
        assert event.keep_bar is True
        assert event.origin is not None
        assert event.origin.consume_on_accept is True
        assert event.origin.bar is bar
        assert event.origin.stack is stack_identity
        assert event.origin.item_ids == (bar._stack.selected_item.item_id,)
        assert bar.all_prompt_texts() == original_texts
        assert tuple(item.item_id for item in bar._stack.items) == original_ids
        assert bar._stack.selected_index == original_selection
        assert bar.current_frontmatter() == original_frontmatter
        assert app.query(PromptInputBar)


async def test_consume_submitted_pane_removes_origin_and_enters_insert() -> None:
    app = CaptureApp("first\n---\n<x>", consume_submitted_pane=False)

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        sibling_id = bar._stack.items[0].item_id

        await pilot.press("escape", "g", "enter")
        await pilot.pause()
        await pilot.pause()

        origin = app.submitted[0].origin
        assert origin is not None
        assert bar.consume_submitted_pane(origin) is True
        await pilot.pause()
        await pilot.pause()

        assert bar.all_prompt_texts() == ["first"]
        assert [item.item_id for item in bar._stack.items] == [sibling_id]
        assert bar.active_text_area()._vim_mode == "insert"
        assert bar.consume_submitted_pane(origin) is False


async def test_consume_submitted_pane_noop_when_stack_replaced() -> None:
    app = CaptureApp("first\n---\nsecond", consume_submitted_pane=False)

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)

        await pilot.press("escape", "g", "enter")
        await pilot.pause()
        await pilot.pause()

        origin = app.submitted[0].origin
        assert origin is not None
        bar.load_stack_from_macro_markdown("replacement\n---\nother")
        await pilot.pause()

        assert bar.consume_submitted_pane(origin) is False
        assert bar.all_prompt_texts() == ["replacement", "other"]


async def test_ctrl_shift_s_no_longer_submits_selected_pane() -> None:
    app = CaptureApp("first\n---\nsecond")

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)

        await pilot.press("ctrl+shift+s")
        await pilot.pause()

        assert app.submitted == []
        assert bar.all_prompt_texts() == ["first", "second"]
