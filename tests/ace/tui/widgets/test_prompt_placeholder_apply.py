"""Composer write-back behavior for raw Prompt Inputs values."""

from __future__ import annotations

from textual.app import App, ComposeResult

from sase.ace.tui.widgets.prompt_input_bar import (
    PlaceholderApplyOutcome,
    PromptInputBar,
)
from sase.ace.tui.widgets.prompt_stack import PromptStackItem, SnippetPaneTarget
from sase.ace.tui.widgets.prompt_text_area import PromptTextArea


class _PromptApplyApp(App[None]):
    ENABLE_COMMAND_PALETTE = False

    def __init__(self, initial_value: str) -> None:
        super().__init__()
        self._initial_value = initial_value

    def compose(self) -> ComposeResult:
        yield PromptInputBar(
            initial_value=self._initial_value,
            id="prompt-input-bar",
        )


def _text_area(bar: PromptInputBar, item: PromptStackItem) -> PromptTextArea:
    return bar.query_one(f"#{bar._pane_id(item)}", PromptTextArea)


def _snippet_target() -> SnippetPaneTarget:
    return SnippetPaneTarget(
        trigger="todo",
        read_path="/tmp/sase.yml",
        write_path="/tmp/sase.yml",
        display_path="~/sase.yml",
        apply_target=None,
        via_chezmoi=False,
        exists=False,
        loaded_body=None,
        loaded_fingerprint=None,
    )


async def test_whole_stack_apply_preserves_panes_frontmatter_and_auxiliary() -> None:
    prompt = (
        "---\nname: demo\n---\nFirst <target> and `<target>`.\n"
        "---\nSecond <target> in <file>."
    )
    app = _PromptApplyApp(prompt)

    async with app.run_test(size=(90, 32)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        stack = bar._stack
        frontmatter = stack.frontmatter
        agent_items = list(stack.agent_items)
        agent_ids = tuple(item.item_id for item in agent_items)
        assert len(agent_items) == 2

        stack.append_snippet_pane("snippet <untouched>", _snippet_target())
        bar._rebuild_stack(enter_mode="insert")
        await pilot.pause()
        bar.focus_item(0)
        first_area = _text_area(bar, agent_items[0])
        first_area._enter_normal_mode()
        first_area.cursor_location = (0, len("First <target> and "))
        before_undo = [
            len(_text_area(bar, item).history._undo_stack) for item in agent_items
        ]

        outcome = bar.apply_placeholder_values(
            stack,
            agent_ids,
            {"target": "path---continued", "file": "output.txt"},
        )
        await pilot.pause()

        assert outcome == PlaceholderApplyOutcome(
            changed_pane_count=2,
            applied_name_count=2,
            remaining_count=0,
        )
        assert stack is bar._stack
        assert stack.frontmatter == frontmatter
        assert [item.item_id for item in stack.agent_items] == list(agent_ids)
        assert stack.agent_texts == [
            "First path---continued and `<target>`.",
            "Second path---continued in output.txt.",
        ]
        assert stack.auxiliary_item is not None
        assert stack.auxiliary_item.text == "snippet <untouched>"
        assert len(stack.items) == 3
        assert [
            len(_text_area(bar, item).history._undo_stack) for item in agent_items
        ] == [count + 1 for count in before_undo]
        assert first_area._vim_mode == "normal"
        assert first_area.has_focus

        for index, (item, expected) in enumerate(
            zip(
                agent_items,
                [
                    "First <target> and `<target>`.",
                    "Second <target> in <file>.",
                ],
                strict=True,
            )
        ):
            area = _text_area(bar, item)
            bar.focus_item(index)
            await pilot.pause()
            await pilot.press("escape", "u")
            assert area.text == expected


async def test_selected_pane_apply_does_not_touch_matching_sibling() -> None:
    app = _PromptApplyApp("First <target>\n---\nSecond <target>")

    async with app.run_test(size=(90, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        stack = bar._stack
        first, second = stack.agent_items
        bar.focus_item(0)
        origin_mode_area = _text_area(bar, first)
        origin_mode_area._enter_normal_mode()

        outcome = bar.apply_placeholder_values(
            stack,
            (first.item_id,),
            {"target": "resolved"},
        )
        await pilot.pause()

        assert outcome.changed_pane_count == 1
        assert stack.agent_texts == ["First resolved", "Second <target>"]
        assert origin_mode_area._vim_mode == "normal"
        assert origin_mode_area.has_focus
        assert _text_area(bar, second).text == "Second <target>"


async def test_apply_maps_cursor_keeps_older_undo_and_marks_missing_targets() -> None:
    app = _PromptApplyApp("Use <target> now\n---\nKeep <sibling>")

    async with app.run_test(size=(90, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        stack = bar._stack
        target, sibling = stack.agent_items
        bar.focus_item(0)
        area = _text_area(bar, target)
        await pilot.press("end", "!")
        await pilot.pause()
        before_apply = "Use <target> now!"
        assert area.text == before_apply
        area.cursor_location = (0, len("Use <target> "))

        outcome = bar.apply_placeholder_values(
            stack,
            (target.item_id, "removed-pane"),
            {"target": "a longer value"},
        )

        assert outcome.changed_pane_count == 1
        assert outcome.applied_name_count == 1
        assert outcome.missing_item_ids == ("removed-pane",)
        assert area.text == "Use a longer value now!"
        assert area.cursor_location == (0, len("Use a longer value "))

        await pilot.press("escape", "u")
        assert area.text == before_apply
        await pilot.press("u")
        assert area.text == "Use <target> now"
        assert _text_area(bar, sibling).text == "Keep <sibling>"


async def test_stale_stack_returns_without_editing() -> None:
    app = _PromptApplyApp("Use <target>")

    async with app.run_test(size=(90, 24)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        original = bar._stack
        replacement = type(original).single("New <target>")

        outcome = bar.apply_placeholder_values(
            replacement,
            (replacement.selected_item.item_id,),
            {"target": "resolved"},
        )

        assert outcome.stale is True
        assert outcome.missing_item_ids == (replacement.selected_item.item_id,)
        assert bar._stack is original
        assert bar._stack.agent_texts == ["Use <target>"]
