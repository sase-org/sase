"""Queue-capacity display and editor tests for the custom approval modal."""

from threading import current_thread
from typing import Literal

import pytest
from textual.widgets import Static

from sase.ace.tui.modals._approve_options_inputs import (
    _CapacityInputModal,
    _CapacityInputResult,
)
from sase.ace.tui.modals.approve_options_modal import (
    ApproveOptionsEditPrompt,
    ApproveOptionsModal,
    ApproveOptionsResult,
)
from sase.ace.tui.widgets.single_line_vim_text_area import SingleLineVimTextArea
from sase.macro.queue_directive import QueueCapacity, QueueCapacityMultiplier

from ._approve_options_modal_helpers import ApproveOptionsApp


async def test_capacity_defaults_to_queue_budget_for_all_choices() -> None:
    async with ApproveOptionsApp().run_test() as pilot:
        modal = ApproveOptionsModal(choice="tale")
        pilot.app.push_screen(modal)
        await pilot.pause()

        display = modal.query_one("#approval-capacity-display", Static)
        for key in ("t", "a", "e", "l"):
            await pilot.press(key)
            assert "Default" in str(display.render())
            assert not display.has_class("disabled")


async def test_capacity_one_displays_run_alone_and_is_submitted_for_epic() -> None:
    result: ApproveOptionsResult | ApproveOptionsEditPrompt | None = None

    async with ApproveOptionsApp().run_test() as pilot:

        def on_dismiss(
            r: ApproveOptionsResult | ApproveOptionsEditPrompt | None,
        ) -> None:
            nonlocal result
            result = r

        modal = ApproveOptionsModal(choice="epic", capacity=1)
        pilot.app.push_screen(modal, callback=on_dismiss)
        await pilot.pause()

        display = modal.query_one("#approval-capacity-display", Static)
        assert "1 (run alone)" in str(display.render())

        await pilot.press("enter")
        await pilot.pause()

        assert isinstance(result, ApproveOptionsResult)
        assert result.choice == "epic"
        assert result.capacity == 1


@pytest.mark.parametrize("choice", ["approve", "tale", "epic", "legend"])
@pytest.mark.parametrize(
    ("text", "capacity", "label"),
    [("3", 3, "3"), (".6x", QueueCapacityMultiplier(0.6), "0.6x (20 units now)")],
)
async def test_c_key_sets_and_submits_capacity(
    choice: Literal["approve", "tale", "epic", "legend"],
    text: str,
    capacity: QueueCapacity,
    label: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 32)
    results: list[ApproveOptionsResult | ApproveOptionsEditPrompt | None] = []
    async with ApproveOptionsApp().run_test() as pilot:
        modal = ApproveOptionsModal(choice=choice)
        await pilot.app.push_screen(modal, callback=results.append)
        await pilot.app.workers.wait_for_complete()

        await pilot.press("c")
        await pilot.pause()
        capacity_modal = pilot.app.screen
        assert isinstance(capacity_modal, _CapacityInputModal)
        input_widget = capacity_modal.query_one(
            "#approve-capacity-input",
            SingleLineVimTextArea,
        )
        input_widget.text = text
        input_widget.cursor_location = input_widget.document.end

        await pilot.press("enter")
        await pilot.pause()

        display = modal.query_one("#approval-capacity-display", Static)
        assert str(display.render()) == label
        await pilot.press("c")
        editor = pilot.app.screen.query_one(
            "#approve-capacity-input", SingleLineVimTextArea
        )
        assert editor.text == str(capacity)
        await pilot.press("enter")
        await pilot.press("enter")
        await pilot.pause()
        [result] = results
        assert isinstance(result, ApproveOptionsResult)
        assert result.choice == choice
        assert result.capacity == capacity


async def test_multiplier_preview_without_a_machine_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads = []

    def unavailable() -> int:
        reads.append(current_thread())
        raise OSError("machine limit unavailable")

    monkeypatch.setattr("sase.config.core.get_max_running_agents", unavailable)
    async with ApproveOptionsApp().run_test() as pilot:
        modal = ApproveOptionsModal(capacity=QueueCapacityMultiplier(0.6))
        await pilot.app.push_screen(modal)
        await pilot.app.workers.wait_for_complete()
        assert reads and current_thread() not in reads
        display = modal.query_one("#approval-capacity-display", Static)
        assert str(display.render()) == "0.6x"


async def test_capacity_editor_blank_clears_value() -> None:
    result: _CapacityInputResult | None = None

    async with ApproveOptionsApp().run_test() as pilot:

        def on_dismiss(r: _CapacityInputResult | None) -> None:
            nonlocal result
            result = r

        modal = _CapacityInputModal(3)
        pilot.app.push_screen(modal, callback=on_dismiss)
        await pilot.pause()
        input_widget = modal.query_one("#approve-capacity-input", SingleLineVimTextArea)
        input_widget.text = ""

        await pilot.press("enter")
        await pilot.pause()

        assert result == _CapacityInputResult(None)


@pytest.mark.parametrize("text", ["-1", "0x", "1.5", "150%"])
async def test_capacity_editor_rejects_invalid_value(text: str) -> None:
    result: _CapacityInputResult | None = None

    async with ApproveOptionsApp().run_test() as pilot:

        def on_dismiss(r: _CapacityInputResult | None) -> None:
            nonlocal result
            result = r

        modal = _CapacityInputModal()
        pilot.app.push_screen(modal, callback=on_dismiss)
        await pilot.pause()
        input_widget = modal.query_one("#approve-capacity-input", SingleLineVimTextArea)
        input_widget.text = text
        input_widget.cursor_location = input_widget.document.end

        await pilot.press("enter")
        await pilot.pause()

        assert result is None
        assert isinstance(pilot.app.screen, _CapacityInputModal)
        error = modal.query_one("#approve-capacity-error", Static)
        assert "<M>x" in str(error.render())


async def test_capacity_editor_cancel_keeps_previous_value() -> None:
    async with ApproveOptionsApp().run_test() as pilot:
        modal = ApproveOptionsModal(choice="epic", capacity=3)
        pilot.app.push_screen(modal)
        await pilot.pause()

        await pilot.press("c")
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()

        assert modal._capacity == 3
        display = modal.query_one("#approval-capacity-display", Static)
        assert "3" in str(display.render())


async def test_switching_to_tale_preserves_and_submits_capacity() -> None:
    result: ApproveOptionsResult | ApproveOptionsEditPrompt | None = None

    async with ApproveOptionsApp().run_test() as pilot:

        def on_dismiss(
            r: ApproveOptionsResult | ApproveOptionsEditPrompt | None,
        ) -> None:
            nonlocal result
            result = r

        modal = ApproveOptionsModal(choice="epic", capacity=3)
        pilot.app.push_screen(modal, callback=on_dismiss)
        await pilot.pause()

        display = modal.query_one("#approval-capacity-display", Static)
        for key in ("a", "l", "t"):
            await pilot.press(key)
            assert "3" in str(display.render())
        await pilot.press("enter")
        await pilot.pause()

        assert isinstance(result, ApproveOptionsResult)
        assert result.choice == "tale"
        assert result.capacity == 3


@pytest.mark.parametrize("choice", ["tale", "epic"])
async def test_p_key_preserves_capacity_in_edit_prompt(
    choice: Literal["tale", "epic"],
) -> None:
    result: ApproveOptionsResult | ApproveOptionsEditPrompt | None = None

    async with ApproveOptionsApp().run_test() as pilot:

        def on_dismiss(
            r: ApproveOptionsResult | ApproveOptionsEditPrompt | None,
        ) -> None:
            nonlocal result
            result = r

        modal = ApproveOptionsModal(
            choice=choice,
            coder_prompt="existing prompt",
            wait_spec="sase-a.1",
            capacity=1,
            weight=0,
        )
        pilot.app.push_screen(modal, callback=on_dismiss)
        await pilot.pause()

        await pilot.press("p")
        await pilot.pause()

        assert isinstance(result, ApproveOptionsEditPrompt)
        assert result.choice == choice
        assert result.capacity == 1
        assert result.weight == 0
        assert result.wait_spec == "sase-a.1"


@pytest.mark.parametrize(
    ("prompt", "tale"),
    [
        ("", "Default · 0.75x (24 units now) (worker)"),
        ("%q:20", "Default · 20 (Additional prompt)"),
    ],
)
async def test_blank_capacity_shows_the_plans_own_project(
    monkeypatch: pytest.MonkeyPatch, prompt: str, tale: str
) -> None:
    """The plan's project decides, not the one this screen was opened from."""
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 32)
    monkeypatch.setattr(
        "sase.core.runner_slots._queue_weight._role_config",
        lambda project: (
            {"worker": {"weight": 4, "capacity": "0.75x"}} if project == "heavy" else {}
        ),
    )
    async with ApproveOptionsApp().run_test() as pilot:
        modal = ApproveOptionsModal(
            coder_prompt=prompt,
            planner_action_data={"agent_project_file": "/projects/heavy/heavy.sase"},
        )
        await pilot.app.push_screen(modal)
        await pilot.app.workers.wait_for_complete()
        capacity = modal.query_one("#approval-capacity-display", Static)
        weight = modal.query_one("#approval-weight-display", Static)
        assert str(capacity.render()) == tale
        assert str(weight.render()) == "Default · 4 (worker)"
        # The additional prompt goes to the coder only.
        await pilot.press("e")
        assert str(capacity.render()) == "Default · 0.75x (24 units now) (worker)"
