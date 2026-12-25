"""Tests for macro completion panel rendering.

Private implementation module; import test names from the legacy facade.
"""

from __future__ import annotations

from textual.widgets import Static

from sase.ace.tui.widgets.prompt_input_bar import PromptInputBar
from sase.ace.tui.widgets.prompt_text_area import PromptTextArea

from ._completion_helpers import CompletionTestApp
from ._test_macro_completion_helpers import input_hint, macro_entry, seed_entries


async def test_completion_panel_shows_required_input_names_and_types() -> None:
    entries = [
        macro_entry("review", inputs=(input_hint("path", "path"),)),
        macro_entry("ship"),
    ]
    app = CompletionTestApp()
    async with app.run_test():
        bar = app.query_one(PromptInputBar)
        ta = app.query_one(PromptTextArea)
        ta.load_text("#")
        ta.cursor_location = (0, 1)
        seed_entries(ta, entries)
        assert ta._try_file_completion_tab() is True

        panel = bar.query_one("#prompt-completion", Static)
        rendered = panel.render()
        assert "path: path" in rendered.plain


async def test_completion_panel_shows_macro_description() -> None:
    entries = [
        macro_entry("review", description="Review a selected diff."),
        macro_entry("ship"),
    ]
    app = CompletionTestApp()
    async with app.run_test():
        bar = app.query_one(PromptInputBar)
        ta = app.query_one(PromptTextArea)
        ta.load_text("#")
        ta.cursor_location = (0, 1)
        seed_entries(ta, entries)
        assert ta._try_file_completion_tab() is True

        panel = bar.query_one("#prompt-completion", Static)
        rendered = panel.render()
        assert "#review  macro  Review a selected diff." in rendered.plain


async def test_completion_panel_renders_optional_inputs_distinctly() -> None:
    optional = input_hint(
        "count",
        "int",
        required=False,
        default_display="2",
    )
    entries = [
        macro_entry("configure", inputs=(optional,)),
        macro_entry("deploy"),
    ]
    app = CompletionTestApp()
    async with app.run_test():
        bar = app.query_one(PromptInputBar)
        ta = app.query_one(PromptTextArea)
        ta.load_text("#")
        ta.cursor_location = (0, 1)
        seed_entries(ta, entries)
        assert ta._try_file_completion_tab() is True

        panel = bar.query_one("#prompt-completion", Static)
        rendered = panel.render()
        assert "count?: int=2" in rendered.plain
        assert "rgb(215,175,135) dim" in {str(span.style) for span in rendered.spans}


async def test_completion_panel_handles_macro_with_no_visible_inputs() -> None:
    entries = [
        macro_entry("plain"),
        macro_entry("typed", inputs=(input_hint("path", "path"),)),
    ]
    app = CompletionTestApp()
    async with app.run_test():
        bar = app.query_one(PromptInputBar)
        ta = app.query_one(PromptTextArea)
        ta.load_text("#")
        ta.cursor_location = (0, 1)
        seed_entries(ta, entries)
        assert ta._try_file_completion_tab() is True

        panel = bar.query_one("#prompt-completion", Static)
        rendered = panel.render()
        assert "#plain  macro" in rendered.plain


async def test_slash_skill_multiple_candidates_opens_completion_panel() -> None:
    entries = [
        macro_entry("sase_plan", is_skill=True),
        macro_entry("sase_questions", is_skill=True),
        macro_entry("send"),
    ]
    app = CompletionTestApp()
    async with app.run_test():
        bar = app.query_one(PromptInputBar)
        ta = app.query_one(PromptTextArea)
        ta.load_text("/sase_")
        ta.cursor_location = (0, len("/sase_"))
        seed_entries(ta, entries)
        assert ta._try_file_completion_tab() is True

        panel = bar.query_one("#prompt-completion", Static)
        rendered = panel.render()
        assert ta._file_completion_active is True
        assert ta._completion_kind == "macro"
        assert "/sase_plan  skill" in rendered.plain
        assert "/sase_questions  skill" in rendered.plain
