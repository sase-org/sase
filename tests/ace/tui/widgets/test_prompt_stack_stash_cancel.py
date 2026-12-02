"""Widget tests for prompt-stack stash (<ctrl+s>) and cancel (<ctrl+c>).

Split from ``test_prompt_stack_submit_cancel`` and the original module
re-exports these tests so its import path keeps working.
"""

from __future__ import annotations

from sase.ace.tui.widgets.frontmatter_panel import FrontmatterPanel
from sase.ace.tui.widgets.prompt_input_bar import PromptInputBar
from tests.ace.tui.widgets.prompt_stack_submit_cancel_test_support import CaptureApp

__all__ = [
    "test_ctrl_c_cancels_only_selected_pane_and_keeps_bar",
    "test_ctrl_c_on_final_pane_cancels_whole_bar",
    "test_ctrl_g_ctrl_c_cancel_all_preserves_frontmatter_macros",
    "test_ctrl_g_ctrl_c_cancels_all_panes_from_insert",
    "test_ctrl_g_ctrl_c_cancels_all_panes_from_normal",
    "test_ctrl_g_ctrl_c_from_frontmatter_panel_cancels_all_panes",
    "test_ctrl_s_is_noop_in_feedback_mode",
    "test_ctrl_s_stashes_active_pane",
]


async def test_ctrl_s_stashes_active_pane() -> None:
    app = CaptureApp("first\n---\nsecond\n---\nthird")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)

        await pilot.press("ctrl+s")
        await pilot.pause()
        await pilot.pause()

        assert app.submitted == []
        assert len(app.stashed) == 1
        event = app.stashed[0]
        assert event.source == "current"
        assert event.dismiss_bar is False
        assert [pane.text for pane in event.panes] == ["third"]
        assert event.panes[0].pane_index == 2
        assert bar.all_prompt_texts() == ["first", "second"]


async def test_ctrl_s_is_noop_in_feedback_mode() -> None:
    app = CaptureApp("plan note", mode="feedback")

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()

        await pilot.press("ctrl+s")
        await pilot.pause()

        assert app.submitted == []
        assert app.stashed == []


# --- <ctrl+c>: per-pane cancel ---------------------------------------------


async def test_ctrl_g_ctrl_c_cancels_all_panes_from_insert() -> None:
    app = CaptureApp("first\n---\nsecond\n---\nthird")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()

        await pilot.press("ctrl+g", "ctrl+c")
        await pilot.pause()
        await pilot.pause()

        assert len(app.cancelled) == 1
        event = app.cancelled[0]
        assert event.cancelled_text == "first\n---\nsecond\n---\nthird"
        assert event.keep_bar is False
        assert event.record_segments is False
        assert app.submitted == []


async def test_ctrl_g_ctrl_c_cancels_all_panes_from_normal() -> None:
    app = CaptureApp("first\n---\nsecond\n---\nthird")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()

        await pilot.press("escape", "ctrl+g", "ctrl+c")
        await pilot.pause()
        await pilot.pause()

        assert len(app.cancelled) == 1
        event = app.cancelled[0]
        assert event.cancelled_text == "first\n---\nsecond\n---\nthird"
        assert event.keep_bar is False
        assert event.record_segments is False


async def test_ctrl_g_ctrl_c_cancel_all_preserves_frontmatter_macros() -> None:
    prompt = "---\nmacros:\n  _rules: Follow the checklist\n---\nfirst\n---\nsecond"
    app = CaptureApp(prompt)

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()

        await pilot.press("ctrl+g", "ctrl+c")
        await pilot.pause()
        await pilot.pause()

        assert len(app.cancelled) == 1
        event = app.cancelled[0]
        assert event.cancelled_text == prompt
        assert event.keep_bar is False
        assert event.record_segments is False


async def test_ctrl_g_ctrl_c_from_frontmatter_panel_cancels_all_panes() -> None:
    app = CaptureApp("---\ndescription: keep\n---\nfirst\n---\nsecond")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        bar.focus_frontmatter_panel()
        await pilot.pause()
        await pilot.pause()

        assert app.focused is app.query_one(FrontmatterPanel)
        await pilot.press("ctrl+g", "ctrl+c")
        await pilot.pause()
        await pilot.pause()

        assert len(app.cancelled) == 1
        event = app.cancelled[0]
        assert event.cancelled_text == (
            "---\ndescription: keep\n---\nfirst\n---\nsecond"
        )
        assert event.keep_bar is False
        assert event.record_segments is False


async def test_ctrl_c_cancels_only_selected_pane_and_keeps_bar() -> None:
    app = CaptureApp("first\n---\nsecond\n---\nthird")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)

        await pilot.press("ctrl+c")  # cancel "third"
        await pilot.pause()
        await pilot.pause()

        assert len(app.cancelled) == 1
        event = app.cancelled[0]
        assert event.cancelled_text == "third"
        assert event.keep_bar is True

        assert bar.all_prompt_texts() == ["first", "second"]
        assert app.query(PromptInputBar)  # bar still mounted
        assert app.submitted == []


async def test_ctrl_c_on_final_pane_cancels_whole_bar() -> None:
    app = CaptureApp("solo")

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()

        await pilot.press("ctrl+c")
        await pilot.pause()

        assert len(app.cancelled) == 1
        event = app.cancelled[0]
        assert event.cancelled_text == "solo"
        assert event.keep_bar is False
