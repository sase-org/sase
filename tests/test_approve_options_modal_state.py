"""Choice and prompt-state tests for the custom approval modal."""

from pathlib import Path
from threading import current_thread
from typing import Literal

import pytest
from textual.widgets import Static

from sase.macro.queue_directive import QueueCapacity, QueueCapacityMultiplier
from sase.ace.tui.widgets.single_line_vim_text_area import SingleLineVimTextArea
from sase.ace.tui.modals.approve_options_modal import (
    ApproveOptionsEditPrompt,
    ApproveOptionsModal,
    ApproveOptionsResult,
    _CapacityInputModal,
    _CapacityInputResult,
    _WaitSpecInputModal,
    _WaitSpecInputResult,
)

from ._approve_options_modal_helpers import ApproveOptionsApp


async def test_default_choice_is_tale() -> None:
    async with ApproveOptionsApp().run_test() as pilot:
        modal = ApproveOptionsModal()
        pilot.app.push_screen(modal)
        await pilot.pause()

        row = modal.query_one("#approval-choice-tale", Static)

        assert "selected" in row.classes
        assert "sdd/plans (tier: tale)" in str(row.render())


async def test_constructor_restores_explicit_choice() -> None:
    async with ApproveOptionsApp().run_test() as pilot:
        modal = ApproveOptionsModal(choice="epic", coder_prompt="do the thing")
        pilot.app.push_screen(modal)
        await pilot.pause()

        epic_row = modal.query_one("#approval-choice-epic", Static)
        prompt_display = modal.query_one("#coder-prompt-display", Static)

        assert "selected" in epic_row.classes
        assert "sdd/plans (tier: epic)" in str(epic_row.render())
        assert "do the thing" in str(prompt_display.render())


async def test_legacy_no_commit_state_maps_to_approve_choice() -> None:
    async with ApproveOptionsApp().run_test() as pilot:
        modal = ApproveOptionsModal(commit_plan=False, run_coder=True)
        pilot.app.push_screen(modal)
        await pilot.pause()

        row = modal.query_one("#approval-choice-approve", Static)

        assert "selected" in row.classes
        assert "No SDD commit" in str(row.render())


async def test_action_keys_select_choices() -> None:
    async with ApproveOptionsApp().run_test() as pilot:
        modal = ApproveOptionsModal()
        pilot.app.push_screen(modal)
        await pilot.pause()

        await pilot.press("a")
        await pilot.pause()
        assert "selected" in modal.query_one("#approval-choice-approve", Static).classes

        await pilot.press("e")
        await pilot.pause()
        assert "selected" in modal.query_one("#approval-choice-epic", Static).classes


async def test_enter_returns_selected_choice() -> None:
    result: ApproveOptionsResult | ApproveOptionsEditPrompt | None = None

    async with ApproveOptionsApp().run_test() as pilot:

        def on_dismiss(
            r: ApproveOptionsResult | ApproveOptionsEditPrompt | None,
        ) -> None:
            nonlocal result
            result = r

        modal = ApproveOptionsModal(choice="approve")
        pilot.app.push_screen(modal, callback=on_dismiss)
        await pilot.pause()

        await pilot.press("enter")
        await pilot.pause()

        assert isinstance(result, ApproveOptionsResult)
        assert result.choice == "approve"
        assert result.commit_plan is False
        assert result.run_coder is True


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


async def test_p_key_preserves_choice_in_edit_prompt() -> None:
    result: ApproveOptionsResult | ApproveOptionsEditPrompt | None = None

    async with ApproveOptionsApp().run_test() as pilot:

        def on_dismiss(
            r: ApproveOptionsResult | ApproveOptionsEditPrompt | None,
        ) -> None:
            nonlocal result
            result = r

        modal = ApproveOptionsModal(
            choice="epic",
            coder_prompt="existing prompt",
            wait_spec="sase-a.1",
        )
        pilot.app.push_screen(modal, callback=on_dismiss)
        await pilot.pause()

        await pilot.press("p")
        await pilot.pause()

        assert isinstance(result, ApproveOptionsEditPrompt)
        assert result.choice == "epic"
        assert result.commit_plan is True
        assert result.run_coder is True
        assert result.coder_prompt == "existing prompt"
        assert result.wait_spec == "sase-a.1"


async def test_long_prompt_truncated_in_display() -> None:
    async with ApproveOptionsApp().run_test() as pilot:
        long_prompt = "a" * 100
        modal = ApproveOptionsModal(coder_prompt=long_prompt)
        pilot.app.push_screen(modal)
        await pilot.pause()

        prompt_display = modal.query_one("#coder-prompt-display", Static)
        display_text = str(prompt_display.render())
        assert "..." in display_text
        assert len(display_text) < len(long_prompt)


async def test_empty_prompt_shows_none() -> None:
    async with ApproveOptionsApp().run_test() as pilot:
        modal = ApproveOptionsModal()
        pilot.app.push_screen(modal)
        await pilot.pause()

        prompt_display = modal.query_one("#coder-prompt-display", Static)
        display_text = str(prompt_display.render())
        assert "none" in display_text


async def test_title_and_footer_use_custom_label() -> None:
    async with ApproveOptionsApp().run_test() as pilot:
        modal = ApproveOptionsModal()
        pilot.app.push_screen(modal)
        await pilot.pause()

        title = modal.query_one("#approve-options-title", Static)
        footer = modal.query_one("#approve-options-footer", Static)

        title_text = str(title.render())
        footer_text = str(footer.render())

        assert "Custom Approval" in title_text
        assert "a/t/e" in footer_text
        assert "Capacity" in footer_text
        assert "Tale Options" not in title_text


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
    [("3", 3, "3"), (".6x", QueueCapacityMultiplier(0.6), "0.6x (19.2 units now)")],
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
    ("roles", "coder", "epic"),
    [
        ({}, "1 (worker)", "1 (worker)"),
        ({"worker": 4}, "4 (worker)", "4 (worker)"),
    ],
)
async def test_blank_weight_tracks_the_selected_action(
    roles: dict[str, float], coder: str, epic: str
) -> None:
    from tests._queue_role_weight_helpers import role_weights

    async with ApproveOptionsApp().run_test() as pilot:
        with role_weights(roles):
            modal = ApproveOptionsModal()
            await pilot.app.push_screen(modal)
            await pilot.app.workers.wait_for_complete()
            display = modal.query_one("#approval-weight-display", Static)
            for key, expected in (("a", coder), ("t", coder), ("e", epic), ("l", epic)):
                await pilot.press(key)
                assert str(display.render()) == f"Default · {expected}"


def _multi_phase_plan(tmp_path: Path, sizes: tuple[str, ...], tier: str) -> str:
    phases = "".join(
        f"  - id: p{index}\n    title: Part {index}\n    depends_on: []\n"
        f"    size: {size}\n    description: Build part {index}.\n"
        for index, size in enumerate(sizes)
    )
    path = tmp_path / "plan.md"
    path.write_text(
        f"---\ntier: {tier}\ntitle: Ship it\ngoal: Ship it.\n"
        f"{'research: research:202612/x.md' if tier == 'legend' else ''}\n"
        f"phases:\n{phases}---\n"
        "# Plan\n\nBuild the parts.\n",
        encoding="utf-8",
    )
    return str(path)


@pytest.mark.parametrize(
    ("sizes", "worker", "expected", "alone"),
    [
        (("small", "medium"), 4, "4 (worker)", True),
        (("small", "large"), 4, "4 (worker), large phases 1", True),
        (("small", "large"), 0.5, "0.5 (worker), large phases 1", False),
        (("large", "xlarge"), 4, "4 (worker), large phases 1", True),
        (("large",), 0.5, "0.5 (worker), large phases 1", False),
        (("small", "large"), None, "1 (worker)", True),
        (("xlarge", "xlarge"), 4, "4 (worker), large phases 1", True),
        (("small", "xlarge", "xlarge"), 4, "4 (worker), large phases 1", True),
    ],
)
async def test_blank_epic_weight_names_the_phases_that_plan_first(
    tmp_path: Path,
    sizes: tuple[str, ...],
    worker: float | None,
    expected: str,
    alone: bool,
) -> None:
    from tests._queue_role_weight_helpers import role_weights

    tier = "legend" if sizes.count("xlarge") > 1 else "epic"
    plan_file = _multi_phase_plan(tmp_path, sizes, tier)
    async with ApproveOptionsApp().run_test() as pilot:
        with role_weights({"worker": worker}):
            modal = ApproveOptionsModal(choice="epic", capacity=1, plan_file=plan_file)
            await pilot.app.push_screen(modal)
            await pilot.app.workers.wait_for_complete()
            weight = modal.query_one("#approval-weight-display", Static)
            capacity = modal.query_one("#approval-capacity-display", Static)
            assert str(weight.render()) == f"Default · {expected}"
            assert ("alone" in str(capacity.render())) is alone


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


@pytest.mark.parametrize("content", [None, "not a plan", "---\ntier: epic\n---\n"])
async def test_an_unreadable_plan_keeps_the_plain_epic_weight(
    tmp_path: Path, content: str | None
) -> None:
    from tests._queue_role_weight_helpers import role_weights

    plan_file = tmp_path / "plan.md"
    if content is not None:
        plan_file.write_text(content, encoding="utf-8")
    async with ApproveOptionsApp().run_test() as pilot:
        with role_weights({"worker": 4}):
            modal = ApproveOptionsModal(choice="epic", plan_file=str(plan_file))
            await pilot.app.push_screen(modal)
            await pilot.app.workers.wait_for_complete()
            weight = modal.query_one("#approval-weight-display", Static)
            assert str(weight.render()) == "Default · 4 (worker)"


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("", "0.5 (worker)"),
        ("%q(w=0.25)", "0.25 (Additional prompt)"),
    ],
)
async def test_phase_and_edited_prompt_weight_beat_coder_setting(
    tmp_path: Path, prompt: str, expected: str
) -> None:
    from tests._queue_role_weight_helpers import planner, role_weights

    phase = planner(tmp_path, queue_weight=0.5, queue_weight_role="epic_phase")
    async with ApproveOptionsApp().run_test() as pilot:
        with role_weights({"worker": 4}):
            modal = ApproveOptionsModal(
                coder_prompt=prompt,
                capacity=1,
                planner_action_data={"artifacts_dir": str(phase)},
            )
            await pilot.app.push_screen(modal)
            await pilot.app.workers.wait_for_complete()
            assert (
                str(modal.query_one("#approval-weight-display", Static).render())
                == f"Default · {expected}"
            )
            assert "alone" not in str(
                modal.query_one("#approval-capacity-display", Static).render()
            )


@pytest.mark.parametrize(("text", "label"), [("0", "0 (adds no load)"), ("2", "2")])
async def test_weight_editor_validates_and_carries_override_across_actions(
    text: str, label: str
) -> None:
    results: list[ApproveOptionsResult | ApproveOptionsEditPrompt | None] = []
    async with ApproveOptionsApp().run_test() as pilot:
        modal = ApproveOptionsModal(capacity=1)
        await pilot.app.push_screen(modal, callback=results.append)
        await pilot.press("W")
        editor = pilot.app.screen
        field = editor.query_one("#approve-weight-input", SingleLineVimTextArea)
        field.text = "-1"
        await pilot.press("enter")
        assert "non-negative" in str(
            editor.query_one("#approve-weight-error", Static).render()
        )
        field.text = text
        await pilot.press("enter")
        for key in ("e", "l", "a", "t"):
            await pilot.press(key)
            assert (
                str(modal.query_one("#approval-weight-display", Static).render())
                == label
            )
            assert (
                "alone"
                in str(modal.query_one("#approval-capacity-display", Static).render())
            ) == (text == "2")
        await pilot.press("enter")
        [result] = results
        assert isinstance(result, ApproveOptionsResult)
        assert result.weight == float(text)


async def test_blank_weight_clears_override_and_restores_literal() -> None:
    async with ApproveOptionsApp().run_test() as pilot:
        modal = ApproveOptionsModal(weight=2, coder_prompt="%q(w=0.25)")
        await pilot.app.push_screen(modal)
        await pilot.press("W", "escape", "escape")
        assert modal._weight == 2
        await pilot.press("W")
        pilot.app.screen.query_one(
            "#approve-weight-input", SingleLineVimTextArea
        ).text = ""
        await pilot.press("enter")
        assert modal._weight is None
        assert "0.25 (Additional prompt)" in str(
            modal.query_one("#approval-weight-display", Static).render()
        )
