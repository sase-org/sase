"""Widget tests for prompt-stack submit, stash, and cancel semantics.

Covers the core interaction behavior of the multi-agent prompt stack:

- ``<enter>`` opens a submit chooser for non-empty agent prompts by default.
- ``g<enter>`` submits only the selected pane and keeps the bar mounted
  while other panes remain, dropping an empty selected pane instead of launching
  it. The selected pane stays mounted until launch acceptance consumes it.
- ``<enter>`` on the final pane opens the chooser, then confirms the whole-bar
  unmount path.
- ``<ctrl+s>`` stashes the active pane.
- ``<ctrl+c>`` cancels only the selected pane and keeps the bar mounted while
  other panes remain.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.ace.tui.modals.prompt_submit_choice_modal import PromptSubmitChoiceModal
from sase.ace.tui.widgets.frontmatter_panel import FrontmatterPanel
from sase.ace.tui.widgets.prompt_input_bar import PromptInputBar
from sase.ace.tui.widgets.prompt_stack import MacroBinding
from tests.ace.tui.widgets.prompt_stack_submit_cancel_test_support import CaptureApp


# --- <enter>: submit-choice modal ------------------------------------------


def _target_binding(tmp_path: Path, body: str = "draft\n") -> MacroBinding:
    source = tmp_path / "draft.md"
    source.write_text(body, encoding="utf-8")
    return MacroBinding.for_file(source, reference="#draft")


def _submit_choice_rows(modal: PromptSubmitChoiceModal) -> list[str]:
    return [
        str(row.render())
        for row in modal.query(".prompt-submit-choice-row")
        if hasattr(row, "render")
    ]


async def test_enter_with_open_completion_pushes_submit_choice_modal() -> None:
    app = CaptureApp("first\n---\nalpha alpine al")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        ta = bar.active_text_area()

        await pilot.press("ctrl+t")
        assert ta._file_completion_active is True
        narrowed = ta.text

        await pilot.press("enter")
        await pilot.pause()

        assert isinstance(app.screen, PromptSubmitChoiceModal)
        assert app.submitted == []
        assert ta.text == narrowed
        assert ta._file_completion_active is False


async def test_enter_on_multi_pane_pushes_submit_choice_modal() -> None:
    app = CaptureApp("first\n---\nsecond\n---\nthird")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()

        await pilot.press("enter")
        await pilot.pause()

        assert isinstance(app.screen, PromptSubmitChoiceModal)
        assert app.submitted == []
        assert app.query(PromptInputBar)


async def test_untargeted_multi_pane_choice_rows_are_unchanged() -> None:
    app = CaptureApp("first\n---\nsecond")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()

        await pilot.press("enter")
        await pilot.pause()

        assert isinstance(app.screen, PromptSubmitChoiceModal)
        assert _submit_choice_rows(app.screen) == [
            ("  enter/a   Submit all\n      Launch all 2 prompts as one macro swarm."),
            (
                "  c   Submit current\n"
                "      Launch only the selected prompt as a single agent."
            ),
            "  enter/a all · c current · esc/q cancel",
        ]


async def test_enter_on_targeted_single_pane_pushes_submit_choice_modal(
    tmp_path: Path,
) -> None:
    app = CaptureApp("draft")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        bar.target_macro(_target_binding(tmp_path), source_markdown="draft")

        await pilot.press("enter")
        await pilot.pause()

        assert isinstance(app.screen, PromptSubmitChoiceModal)
        rows = _submit_choice_rows(app.screen)
        assert any("Launch agent" in row for row in rows)
        assert any("Save to" in row and "#draft" in row for row in rows)
        assert any("No unsaved changes since the last save." in row for row in rows)
        assert any("Save as a new macro" in row for row in rows)
        assert not any("Submit all" in row for row in rows)
        assert app.submitted == []


async def test_targeted_single_choice_send_submits_draft(tmp_path: Path) -> None:
    app = CaptureApp("draft")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        bar.target_macro(_target_binding(tmp_path), source_markdown="draft")

        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("s")
        await pilot.pause()

        assert [event.value for event in app.submitted] == ["draft"]
        assert app.write_macro_requested == []


async def test_targeted_single_choice_write_posts_write_request(
    tmp_path: Path,
) -> None:
    app = CaptureApp("draft")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        binding = _target_binding(tmp_path)
        bar = app.query_one(PromptInputBar)
        bar.target_macro(binding, source_markdown="draft")

        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("w")
        await pilot.pause()

        assert app.submitted == []
        assert len(app.write_macro_requested) == 1
        assert app.write_macro_requested[0].binding == binding
        assert [pane.text for pane in app.write_macro_requested[0].panes] == ["draft"]


async def test_targeted_single_choice_save_as_posts_save_as_request(
    tmp_path: Path,
) -> None:
    app = CaptureApp("draft")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        bar.target_macro(_target_binding(tmp_path), source_markdown="draft")

        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("X")
        await pilot.pause()

        assert app.submitted == []
        assert len(app.save_as_macro_requested) == 1
        assert [pane.text for pane in app.save_as_macro_requested[0].panes] == ["draft"]


async def test_targeted_multi_pane_choice_rows_include_launch_and_save(
    tmp_path: Path,
) -> None:
    app = CaptureApp("first\n---\nsecond")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        bar.target_macro(
            _target_binding(tmp_path),
            source_markdown="first\n---\nsecond",
        )

        await pilot.press("enter")
        await pilot.pause()

        assert isinstance(app.screen, PromptSubmitChoiceModal)
        rows = _submit_choice_rows(app.screen)
        assert any("Launch all 2" in row for row in rows)
        assert any("Launch current" in row for row in rows)
        assert any("Save to" in row and "#draft" in row for row in rows)
        assert any("Save as a new macro" in row for row in rows)
        assert (
            rows[-1] == "  enter/a all · c current · w save · X save as · esc/q cancel"
        )


async def test_targeted_submit_choice_dirty_copy_names_write_path(
    tmp_path: Path,
) -> None:
    app = CaptureApp("draft")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        binding = _target_binding(tmp_path)
        bar = app.query_one(PromptInputBar)
        bar.target_macro(binding, source_markdown="draft")
        bar.active_text_area().text = "edited"

        await pilot.press("enter")
        await pilot.pause()

        rows = _submit_choice_rows(app.screen)
        assert any("Overwrite" in row and "draft.md" in row for row in rows)
        assert not any("No unsaved changes since the last save." in row for row in rows)


@pytest.mark.parametrize("choice_key", ["enter", "a"])
async def test_submit_choice_all_submits_whole_stack(choice_key: str) -> None:
    app = CaptureApp("first\n---\nsecond\n---\nthird")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()

        await pilot.press("enter")
        await pilot.pause()
        await pilot.press(choice_key)
        await pilot.pause()

        assert len(app.submitted) == 1
        event = app.submitted[0]
        assert event.value == "first\n---\nsecond\n---\nthird"
        assert event.whole_stack is True
        assert event.keep_bar is False
        assert event.origin is not None
        assert event.origin.consume_on_accept is False
        assert event.origin.item_ids == ("p0", "p1", "p2")


async def test_submit_choice_ctrl_s_is_inert() -> None:
    app = CaptureApp("first\n---\nsecond")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)

        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, PromptSubmitChoiceModal)

        await pilot.press("ctrl+s")
        await pilot.pause()

        assert isinstance(app.screen, PromptSubmitChoiceModal)
        assert app.submitted == []
        assert app.stashed == []
        assert app.cancelled == []
        assert bar.all_prompt_texts() == ["first", "second"]


async def test_submit_choice_current_submits_selected_pane() -> None:
    app = CaptureApp("first\n---\nsecond\n---\nthird")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)

        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("c")
        await pilot.pause()
        await pilot.pause()

        assert len(app.submitted) == 1
        event = app.submitted[0]
        assert event.value == "third"
        assert event.keep_bar is True
        assert event.whole_stack is False
        assert event.origin is not None
        assert event.origin.consume_on_accept is True
        assert event.origin.bar is bar
        assert event.origin.item_ids == ("p2",)
        assert bar.all_prompt_texts() == ["first", "second"]


@pytest.mark.parametrize("cancel_key", ["escape", "q"])
async def test_submit_choice_cancel_cancels_without_mutating_stack(
    cancel_key: str,
) -> None:
    app = CaptureApp("first\n---\nsecond\n---\nthird")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)

        await pilot.press("enter")
        await pilot.pause()
        await pilot.press(cancel_key)
        await pilot.pause()

        assert app.submitted == []
        assert app.cancelled == []
        assert bar.all_prompt_texts() == ["first", "second", "third"]
        assert app.query(PromptInputBar)


# --- g<enter>: single selected-pane submit ----------------------------------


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
        assert _submit_choice_rows(app.screen) == [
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


# --- <ctrl+s>: active-pane stash -------------------------------------------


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
