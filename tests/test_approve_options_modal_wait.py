"""Wait-spec display and editor tests for the custom approval modal."""

from textual.widgets import Static

from sase.ace.tui.modals._approve_options_inputs import (
    _WaitSpecInputModal,
    _WaitSpecInputResult,
)
from sase.ace.tui.modals.approve_options_modal import (
    ApproveOptionsEditPrompt,
    ApproveOptionsModal,
    ApproveOptionsResult,
)
from sase.ace.tui.widgets.single_line_vim_text_area import SingleLineVimTextArea

from ._approve_options_modal_helpers import ApproveOptionsApp


async def test_wait_spec_display_and_result_are_canonical() -> None:
    result: ApproveOptionsResult | ApproveOptionsEditPrompt | None = None

    async with ApproveOptionsApp().run_test() as pilot:

        def on_dismiss(
            r: ApproveOptionsResult | ApproveOptionsEditPrompt | None,
        ) -> None:
            nonlocal result
            result = r

        modal = ApproveOptionsModal(
            choice="approve",
            wait_spec="sase-s7.2, bead=sase-64.3",
        )
        pilot.app.push_screen(modal, callback=on_dismiss)
        await pilot.pause()

        wait_display = modal.query_one("#approval-wait-display", Static)
        assert "sase-s7.2,bead=sase-64.3" in str(wait_display.render())

        await pilot.press("enter")
        await pilot.pause()

        assert isinstance(result, ApproveOptionsResult)
        assert result.wait_spec == "sase-s7.2,bead=sase-64.3"


async def test_w_key_sets_wait_spec() -> None:
    async with ApproveOptionsApp().run_test() as pilot:
        modal = ApproveOptionsModal()
        pilot.app.push_screen(modal)
        await pilot.pause()

        await pilot.press("w")
        await pilot.pause()
        wait_modal = pilot.app.screen
        assert isinstance(wait_modal, _WaitSpecInputModal)
        input_widget = wait_modal.query_one(
            "#approve-wait-input",
            SingleLineVimTextArea,
        )
        input_widget.text = "sase-a.1, bead=sase-vs.4"
        input_widget.cursor_location = input_widget.document.end

        await pilot.press("enter")
        await pilot.pause()

        wait_display = modal.query_one("#approval-wait-display", Static)
        assert "sase-a.1,bead=sase-vs.4" in str(wait_display.render())


async def test_wait_spec_editor_blank_clears_value() -> None:
    result: _WaitSpecInputResult | None = None

    async with ApproveOptionsApp().run_test() as pilot:

        def on_dismiss(r: _WaitSpecInputResult | None) -> None:
            nonlocal result
            result = r

        modal = _WaitSpecInputModal("sase-a.1")
        pilot.app.push_screen(modal, callback=on_dismiss)
        await pilot.pause()
        input_widget = modal.query_one("#approve-wait-input", SingleLineVimTextArea)
        input_widget.text = ""

        await pilot.press("enter")
        await pilot.pause()

        assert result == _WaitSpecInputResult(None)


async def test_wait_spec_editor_rejects_invalid_value() -> None:
    result: _WaitSpecInputResult | None = None

    async with ApproveOptionsApp().run_test() as pilot:

        def on_dismiss(r: _WaitSpecInputResult | None) -> None:
            nonlocal result
            result = r

        modal = _WaitSpecInputModal()
        pilot.app.push_screen(modal, callback=on_dismiss)
        await pilot.pause()
        input_widget = modal.query_one("#approve-wait-input", SingleLineVimTextArea)
        input_widget.text = "time=5m"
        input_widget.cursor_location = input_widget.document.end

        await pilot.press("enter")
        await pilot.pause()

        assert result is None
        assert isinstance(pilot.app.screen, _WaitSpecInputModal)
        error = modal.query_one("#approve-wait-error", Static)
        assert "does not accept time=" in str(error.render())


async def test_wait_spec_editor_lists_turn_and_hood_entries() -> None:
    async with ApproveOptionsApp().run_test() as pilot:
        modal = _WaitSpecInputModal()
        pilot.app.push_screen(modal)
        await pilot.pause()

        hint = modal.query_one("#approve-wait-hint", Static)
        rendered_hint = str(hint.render())
        assert "turn=<agent>" in rendered_hint
        assert "hood=<name>" in rendered_hint

        input_widget = modal.query_one("#approve-wait-input", SingleLineVimTextArea)
        assert "turn=" in input_widget.placeholder


async def test_wait_spec_editor_accepts_turn_entries() -> None:
    result: _WaitSpecInputResult | None = None

    async with ApproveOptionsApp().run_test() as pilot:

        def on_dismiss(r: _WaitSpecInputResult | None) -> None:
            nonlocal result
            result = r

        modal = _WaitSpecInputModal()
        pilot.app.push_screen(modal, callback=on_dismiss)
        await pilot.pause()
        input_widget = modal.query_one("#approve-wait-input", SingleLineVimTextArea)
        input_widget.text = "alice, turn=bob"
        input_widget.cursor_location = input_widget.document.end

        await pilot.press("enter")
        await pilot.pause()

        assert result == _WaitSpecInputResult("alice,turn=bob")


async def test_wait_for_row_marks_turn_entries() -> None:
    async with ApproveOptionsApp().run_test() as pilot:
        modal = ApproveOptionsModal(
            choice="approve",
            wait_spec="alice,turn=16h,bead=sase-64.3",
        )
        pilot.app.push_screen(modal)
        await pilot.pause()

        wait_display = modal.query_one("#approval-wait-display", Static)
        rendered = str(wait_display.render())
        assert "16h (turn)" in rendered
        assert "turn=16h" not in rendered
        assert "alice" in rendered
        assert "bead=sase-64.3" in rendered
