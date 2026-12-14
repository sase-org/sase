"""Widget tests for prompt-stack submit-choice modal (<enter>).

Split from ``test_prompt_stack_submit_cancel``; shared helpers live in
``_prompt_stack_submit_cancel_shared`` and the original module re-exports these
tests so its import path keeps working.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.ace.tui.modals.prompt_submit_choice_modal import PromptSubmitChoiceModal
from sase.ace.tui.widgets.prompt_input_bar import PromptInputBar
from sase.ace.tui.widgets.prompt_stack import MacroBinding
from tests.ace.tui.widgets._prompt_stack_submit_cancel_shared import (
    submit_choice_rows,
    wait_for_submit_counts,
)
from tests.ace.tui.widgets.prompt_stack_submit_cancel_test_support import CaptureApp

__all__ = [
    "test_enter_on_multi_pane_pushes_submit_choice_modal",
    "test_enter_on_targeted_single_pane_pushes_submit_choice_modal",
    "test_enter_with_open_completion_pushes_submit_choice_modal",
    "test_submit_choice_all_submits_whole_stack",
    "test_submit_choice_cancel_cancels_without_mutating_stack",
    "test_submit_choice_ctrl_s_is_inert",
    "test_submit_choice_current_submits_selected_pane",
    "test_targeted_multi_pane_choice_rows_include_launch_and_save",
    "test_targeted_single_choice_save_as_posts_save_as_request",
    "test_targeted_single_choice_send_submits_draft",
    "test_targeted_single_choice_write_posts_write_request",
    "test_targeted_submit_choice_dirty_copy_names_write_path",
    "test_untargeted_multi_pane_choice_rows_count_the_stack",
]


def _target_binding(tmp_path: Path, body: str = "draft\n") -> MacroBinding:
    source = tmp_path / "draft.md"
    source.write_text(body, encoding="utf-8")
    return MacroBinding.for_file(source, reference="#draft")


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


async def test_untargeted_multi_pane_choice_rows_count_the_stack() -> None:
    app = CaptureApp("first\n---\nsecond")

    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.pause()

        await pilot.press("enter")
        await pilot.pause()

        assert isinstance(app.screen, PromptSubmitChoiceModal)
        await wait_for_submit_counts(pilot)
        assert submit_choice_rows(app.screen) == [
            (
                "  enter/a   Submit all · 2 agents\n"
                "      Launch all 2 prompts as one macro swarm."
            ),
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
        rows = submit_choice_rows(app.screen)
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
        rows = submit_choice_rows(app.screen)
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

        rows = submit_choice_rows(app.screen)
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
