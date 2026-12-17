"""Composer ``g<`` opener for filling raw placeholders without launching."""

from __future__ import annotations

import pytest
from textual.app import App, ComposeResult
from textual.events import Key
from textual.widgets import Label

from sase.ace.tui.modals.input_collection_modal import InputCollectionModal
from sase.ace.tui.widgets.prompt_input_bar import PromptInputBar
from sase.ace.tui.widgets.single_line_vim_text_area import SingleLineVimTextArea
from sase.agent.prompt_placeholder_inputs import build_prompt_input_plan
from tests.ace.tui.widgets.prompt_g_prefix_hint_test_support import hint_panel


class _FillApp(App[None]):
    """Host a prompt bar and record stash/submit without launching."""

    ENABLE_COMMAND_PALETTE = False

    def __init__(
        self,
        initial_value: str = "",
        *,
        capture_inherited_placeholder_labels: bool = False,
    ) -> None:
        super().__init__()
        self._initial_value = initial_value
        self._capture_inherited_placeholder_labels = (
            capture_inherited_placeholder_labels
        )
        self.stashed: list[PromptInputBar.Stashed] = []
        self.submitted: list[PromptInputBar.Submitted] = []

    def compose(self) -> ComposeResult:
        yield PromptInputBar(
            initial_value=self._initial_value,
            capture_inherited_placeholder_labels=(
                self._capture_inherited_placeholder_labels
            ),
            id="prompt-input-bar",
        )

    def on_prompt_input_bar_stashed(self, event: PromptInputBar.Stashed) -> None:
        self.stashed.append(event)

    def on_prompt_input_bar_submitted(self, event: PromptInputBar.Submitted) -> None:
        self.submitted.append(event)


async def _open_fill(pilot, *, via: str) -> InputCollectionModal:
    if via == "g<":
        await pilot.press("escape", "g", "less_than_sign")
    elif via == "ctrl+g-insert":
        await pilot.press("ctrl+g", "less_than_sign")
    elif via == "ctrl+g-normal":
        await pilot.press("escape", "ctrl+g", "less_than_sign")
    else:
        raise AssertionError(via)
    await pilot.pause()
    modal = pilot.app.screen
    assert isinstance(modal, InputCollectionModal)
    assert modal._mode == "fill"
    return modal


async def _restore_stashed(
    pilot,
    bar: PromptInputBar,
    event: PromptInputBar.Stashed,
) -> None:
    """Reload captured panes the way a dismissed composer remounts empty."""
    bar.active_text_area().text = ""
    bar._sync_state_from_widgets()
    bar.restore_stashed_entries([(pane.text, pane.frontmatter) for pane in event.panes])
    await pilot.pause()


@pytest.mark.parametrize("via", ("g<", "ctrl+g-insert", "ctrl+g-normal"))
async def test_g_less_than_opens_fill_mode_from_each_prefix(via: str) -> None:
    app = _FillApp("Use <file> and <target>")

    async with app.run_test(size=(90, 30)) as pilot:
        await pilot.pause()
        modal = await _open_fill(pilot, via=via)
        assert str(modal.query_one("#modal-title", Label).content) == (
            "Fill placeholders"
        )
        assert app.submitted == []
        assert app.stashed == []


async def test_g_less_than_named_key_without_character_opens_fill() -> None:
    app = _FillApp("Use <file>")

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        text_area = bar.active_text_area()
        await pilot.press("escape", "g")
        await pilot.pause()
        assert text_area._pending_keys == "g"
        assert text_area._handle_normal_mode_key(Key("less_than_sign", None)) is True
        await pilot.pause()
        assert isinstance(app.screen, InputCollectionModal)


async def test_fill_hint_row_lists_live_tags_not_backticked_only() -> None:
    app = _FillApp("Use <file> and keep `<div>`")

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        panel = hint_panel(bar)
        await pilot.press("escape", "g")
        await pilot.pause()
        plain = panel.render().plain
        assert "g<   fill placeholders (1)" in plain


async def test_apply_fills_matching_tags_across_panes() -> None:
    app = _FillApp("First <target>\n---\nSecond <target> in <file>")

    async with app.run_test(size=(90, 32)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        await _open_fill(pilot, via="g<")
        app.screen.query_one("#field-input-0", SingleLineVimTextArea).text = "resolved"
        await pilot.pause()
        await pilot.press("ctrl+s")
        await pilot.pause()

        assert not isinstance(app.screen, InputCollectionModal)
        assert bar._stack.agent_texts == [
            "First resolved",
            "Second resolved in <file>",
        ]
        assert app.stashed == []
        assert app.submitted == []


async def test_escape_from_fill_leaves_draft_unchanged() -> None:
    app = _FillApp("Use <file>")

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        origin = bar.active_text_area()
        await _open_fill(pilot, via="g<")
        app.screen.query_one("#field-input-0", SingleLineVimTextArea).text = "nope"
        await pilot.press("escape")
        await pilot.pause()
        assert bar.active_text() == "Use <file>"
        assert origin.has_focus
        assert app.stashed == []
        assert app.submitted == []


async def test_fill_works_when_collect_raw_placeholders_is_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.agent.prompt_placeholder_inputs.load_merged_config",
        lambda: {"ace": {"prompt_inputs": {"collect_raw_placeholders": False}}},
    )
    app = _FillApp("Use <file>")

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        await _open_fill(pilot, via="g<")
        app.screen.query_one("#field-input-0", SingleLineVimTextArea).text = "path.txt"
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert bar.active_text() == "Use path.txt"
        assert app.stashed == []


async def test_ctrl_s_in_fill_panel_applies_without_stashing() -> None:
    app = _FillApp("Use <file> and <target>")

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        await _open_fill(pilot, via="ctrl+g-insert")
        app.screen.query_one("#field-input-0", SingleLineVimTextArea).text = "a.txt"
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert bar.active_text() == "Use a.txt and <target>"
        assert app.stashed == []
        assert app.submitted == []


async def test_stash_fill_apply_restash_submit_collects_remaining_tag() -> None:
    prompt = "Use <file> with <target>"
    app = _FillApp(prompt)

    async with app.run_test(size=(90, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)

        await pilot.press("ctrl+s")
        await pilot.pause()
        assert len(app.stashed) == 1
        await _restore_stashed(pilot, bar, app.stashed[0])
        assert bar.active_text() == prompt

        await _open_fill(pilot, via="g<")
        app.screen.query_one("#field-input-0", SingleLineVimTextArea).text = "notes.md"
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert bar.active_text() == "Use notes.md with <target>"

        await pilot.press("ctrl+s")
        await pilot.pause()
        assert len(app.stashed) == 2
        await _restore_stashed(pilot, bar, app.stashed[1])
        assert bar.active_text() == "Use notes.md with <target>"

        await pilot.press("escape", "g", "enter")
        await pilot.pause()
        assert len(app.submitted) == 1
        plan = build_prompt_input_plan(app.submitted[0].value)
        assert [field.text for field in plan.placeholders] == ["target"]
        assert app.submitted[0].value == "Use notes.md with <target>"


async def test_relaunch_inherited_labels_stay_literal_and_new_labels_are_live() -> None:
    command = (
        'sase artifact create -p "<absolute-report-path>" -l '
        '"research:<repo-relative-report-path>"'
    )
    app = _FillApp(
        command,
        capture_inherited_placeholder_labels=True,
    )

    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)
        text_area = bar.active_text_area()
        assert bar._stack.inherited_placeholder_labels == frozenset(
            {"absolute-report-path", "repo-relative-report-path"}
        )

        text_area.text = command + " and <new-label>"
        bar._sync_state_from_widgets()
        text_area._build_highlight_map()
        names = [
            name for row in text_area._highlights.values() for *_range, name in row
        ]
        assert names.count("placeholder.inner") == 1
        assert names.count("placeholder.delimiter") == 2
        assert len(bar._raw_placeholder_fill_plan().placeholders) == 1
        assert bar._raw_placeholder_fill_plan().placeholders[0].text == "new-label"
        await pilot.press("escape", "g")
        await pilot.pause()
        assert "fill placeholders (1)" in hint_panel(bar).render().plain
        inherited_only = bar.apply_placeholder_values(
            bar._stack,
            tuple(item.item_id for item in bar._stack.agent_items),
            {"absolute-report-path": "/tmp/changed"},
        )
        assert inherited_only.changed_pane_count == 0
        assert inherited_only.remaining_count == 1
        assert bar.active_text() == command + " and <new-label>"

        modal = await _open_fill(pilot, via="g<")
        assert [field.text for field in modal._placeholders] == ["new-label"]
        modal.query_one("#field-input-0", SingleLineVimTextArea).text = "ticket-42"
        await pilot.press("ctrl+s")
        await pilot.pause()

        assert bar.active_text() == command + " and ticket-42"
        assert app.stashed == []
        assert app.submitted == []


async def test_fresh_composer_keeps_relaunch_example_labels_live() -> None:
    command = (
        'sase artifact create -p "<absolute-report-path>" -l '
        '"research:<repo-relative-report-path>"'
    )
    app = _FillApp(command)

    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one(PromptInputBar)

        fields = bar._raw_placeholder_fill_plan().placeholders
        assert [field.text for field in fields] == [
            "absolute-report-path",
            "repo-relative-report-path",
        ]
        modal = await _open_fill(pilot, via="g<")
        assert [field.text for field in modal._placeholders] == [
            "absolute-report-path",
            "repo-relative-report-path",
        ]
