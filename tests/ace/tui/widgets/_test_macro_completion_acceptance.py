"""Tests for macro completion acceptance and insertion.

Private implementation module; import test names from the legacy facade.
"""

from __future__ import annotations

from unittest.mock import patch

from textual.widgets.text_area import Selection

from sase.ace.tui.widgets.prompt_text_area import PromptTextArea

from ._completion_helpers import CompletionTestApp
from ._test_macro_completion_helpers import input_hint, macro_entry, seed_entries


async def test_standalone_marker_single_candidate_inserts_canonical_reference() -> None:
    entries = [
        macro_entry("send"),
        macro_entry("sync", prefix="#!", kind="standalone_workflow"),
    ]
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        ta.load_text("#!s")
        ta.cursor_location = (0, 3)
        seed_entries(ta, entries)
        assert ta._try_file_completion_tab() is True

    assert ta.text == "#!sync "
    assert ta._file_completion_active is False


async def test_single_candidate_macro_without_inputs_adds_trailing_space() -> None:
    entries = [macro_entry("none")]
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        ta.load_text("#n")
        ta.cursor_location = (0, 2)
        seed_entries(ta, entries)
        assert ta._try_file_completion_tab() is True

    assert ta.text == "#none "
    assert ta.cursor_location == (0, len("#none "))
    assert ta._active_macro_arg_hint is None


async def test_single_candidate_macro_without_inputs_skips_space_before_punctuation() -> (
    None
):
    entries = [macro_entry("none")]
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        ta.load_text("(#n)")
        ta.cursor_location = (0, len("(#n"))
        seed_entries(ta, entries)
        assert ta._try_file_completion_tab() is True

    assert ta.text == "(#none)"
    assert ta.cursor_location == (0, len("(#none"))
    assert ta._active_macro_arg_hint is None


async def test_single_candidate_macro_before_period_preserves_period() -> None:
    entries = [macro_entry("none")]
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        ta.load_text("(see #n.")
        ta.cursor_location = (0, len("(see #n"))
        seed_entries(ta, entries)
        assert ta._try_file_completion_tab() is True

    assert ta.text == "(see #none."
    assert ta.cursor_location == (0, len("(see #none"))
    assert ta._active_macro_arg_hint is None


async def test_single_candidate_macro_skeleton_lands_before_period() -> None:
    entries = [macro_entry("review", inputs=(input_hint("path", "path"),))]
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        ta.load_text("(see #r.")
        ta.cursor_location = (0, len("(see #r"))
        seed_entries(ta, entries)
        assert ta._try_file_completion_tab() is True

    assert ta.text == "(see #review:."
    assert ta.cursor_location == (0, len("(see #review:"))
    assert ta._active_macro_arg_hint is not None


async def test_single_candidate_macro_required_path_inserts_colon() -> None:
    entries = [macro_entry("review", inputs=(input_hint("path", "path"),))]
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        ta.load_text("#r")
        ta.cursor_location = (0, 2)
        seed_entries(ta, entries)
        assert ta._try_file_completion_tab() is True

    assert ta.text == "#review:"
    assert ta.cursor_location == (0, len("#review:"))
    assert ta._active_macro_arg_hint is not None


async def test_single_candidate_macro_required_text_inserts_double_colon_space() -> (
    None
):
    entries = [macro_entry("write", inputs=(input_hint("body", "text"),))]
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        ta.load_text("#w")
        ta.cursor_location = (0, 2)
        seed_entries(ta, entries)
        assert ta._try_file_completion_tab() is True

    # End-of-line acceptance widens the ``::`` skeleton to the free-form ``:: ``
    # shorthand and parks the cursor after the delimiter space, which ends
    # structured argument hinting.
    assert ta.text == "#write:: "
    assert ta.cursor_location == (0, len("#write:: "))
    assert ta._active_macro_arg_hint is None


async def test_single_candidate_macro_many_inputs_places_cursor_in_parens() -> None:
    entries = [
        macro_entry(
            "many",
            inputs=(
                input_hint("path", "path"),
                input_hint("body", "text", position=1),
            ),
        )
    ]
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        ta.load_text("#m")
        ta.cursor_location = (0, 2)
        seed_entries(ta, entries)
        assert ta._try_file_completion_tab() is True

    assert ta.text == "#many()"
    assert "$0" not in ta.text
    assert ta.cursor_location == (0, len("#many("))
    assert ta._active_macro_arg_hint is not None


async def test_panel_acceptance_uses_macro_completion_skeleton() -> None:
    entries = [
        macro_entry(
            "many", inputs=(input_hint("path", "path"), input_hint("body", "text"))
        ),
        macro_entry("more"),
    ]
    app = CompletionTestApp()
    async with app.run_test() as pilot:
        ta = app.query_one(PromptTextArea)
        ta.load_text("#m")
        ta.cursor_location = (0, 2)
        seed_entries(ta, entries)
        await pilot.press("ctrl+t")
        await pilot.press("ctrl+f")

    assert ta.text == "#many()"
    assert ta.cursor_location == (0, len("#many("))
    assert ta._insert_g_prefix_pending is False


async def test_macro_enter_submits_unexpanded_text_while_menu_is_open() -> None:
    entries = [
        macro_entry(
            "many", inputs=(input_hint("path", "path"), input_hint("body", "text"))
        ),
        macro_entry("more"),
    ]
    app = CompletionTestApp()
    submitted = 0
    async with app.run_test() as pilot:
        ta = app.query_one(PromptTextArea)

        original_submit = ta.action_submit_prompt

        def record_submit() -> None:
            nonlocal submitted
            submitted += 1
            original_submit()

        ta.action_submit_prompt = record_submit  # type: ignore[method-assign]
        ta.load_text("#m")
        ta.cursor_location = (0, 2)
        seed_entries(ta, entries)
        await pilot.press("ctrl+t")
        assert ta._file_completion_active is True
        await pilot.press("enter")

    assert ta.text == "#m"
    assert ta._file_completion_active is False
    assert submitted == 1


async def test_second_ctrl_t_redispatches_macro_menu() -> None:
    entries = [
        macro_entry("many"),
        macro_entry("more"),
    ]
    app = CompletionTestApp()
    async with app.run_test() as pilot:
        ta = app.query_one(PromptTextArea)
        ta.load_text("#m")
        ta.cursor_location = (0, 2)
        seed_entries(ta, entries)
        await pilot.press("ctrl+t")

        assert ta._file_completion_active is True
        assert ta._completion_kind == "macro"

        await pilot.press("ctrl+t")

        assert ta.text == "#m"
        assert ta._file_completion_active is True
        assert ta._completion_kind == "macro"


async def test_ctrl_t_required_text_before_existing_text_keeps_single_space() -> None:
    entries = [macro_entry("ask", inputs=(input_hint("body", "text"),))]
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        ta.load_text("#a here")
        ta.cursor_location = (0, 2)
        seed_entries(ta, entries)
        assert ta._try_file_completion_tab() is True

    # Mid-line acceptance keeps ``::`` so the existing following space is the
    # single delimiter rather than a doubled space.
    assert ta.text == "#ask:: here"


async def test_slash_skill_single_candidate_inserts_slash_reference() -> None:
    entries = [
        macro_entry("sase_plan", inputs=(input_hint("topic", "line"),), is_skill=True),
        macro_entry("sase_regular"),
    ]
    app = CompletionTestApp()
    async with app.run_test():
        ta = app.query_one(PromptTextArea)
        ta.load_text("/sase_p")
        ta.cursor_location = (0, len("/sase_p"))
        seed_entries(ta, entries)
        assert ta._try_file_completion_tab() is True

    assert ta.text == "/sase_plan"
    assert ta._file_completion_active is False
    assert ta._active_macro_arg_hint is None


async def test_auto_macro_completion_accept_in_live_snippet_keeps_caret_and_spacer() -> (
    None
):
    work_template = (
        "Can you help me complete the work associated with $1? #plan %m:@xlarge $2"
    )
    app = CompletionTestApp({"work": work_template})
    async with app.run_test() as pilot:
        ta = app.query_one(PromptTextArea)
        seed_entries(
            ta,
            [
                macro_entry(
                    "grill",
                    inputs=(
                        input_hint(
                            "model_name",
                            "line",
                            required=False,
                            default_display="codex/gpt-6.3-astra",
                        ),
                    ),
                )
            ],
        )

        ta.load_text("work")
        ta.cursor_location = (0, len("work"))
        with patch.object(
            type(ta),
            "_ace_app",
            new_callable=lambda: property(lambda _self: app),
        ):
            assert ta._try_expand_snippet() is True

        value = "the ^fix-f-keymap task in the ~/bob/bob.md file"
        ta._replace_via_keyboard(value, ta.cursor_location, ta.cursor_location)
        assert ta.text[ta._absolute_offset(ta.cursor_location)] == "?"
        assert ta._snippet_session.index == 0

        await pilot.press("right", "space", "#", "g", "r")

        assert "? #gr #plan" in ta.text
        assert ta._file_completion_active is True
        assert ta._completion_kind == "macro"
        assert [c.insertion for c in ta._file_completion_candidates] == ["#grill"]

        await pilot.press("ctrl+f")

        assert "? #grill  #plan" in ta.text
        spacer_offset = ta.text.index("? #grill  #plan") + len("? #grill")
        assert ta.selection == Selection.cursor(
            ta._location_from_absolute(spacer_offset + 1)
        )
        assert ta.selected_text == ""
        assert ta._pending_macro_completion_spacer is not None
        assert ta._pending_macro_completion_spacer.spacer_offset == spacer_offset
        assert ta._snippet_session.index == 0

        await pilot.press("tab")

        assert "? #grill #plan" in ta.text
        assert "? #grill  #plan" not in ta.text
        assert ta._pending_macro_completion_spacer is None
        assert ta._snippet_session.index == 1
        assert ta.cursor_location == (0, len(ta.text))
