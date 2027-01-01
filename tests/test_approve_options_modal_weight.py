"""Queue-weight display and editor tests for the custom approval modal."""

from pathlib import Path

import pytest
from textual.widgets import Static

from sase.ace.tui.modals.approve_options_modal import (
    ApproveOptionsEditPrompt,
    ApproveOptionsModal,
    ApproveOptionsResult,
)
from sase.ace.tui.widgets.single_line_vim_text_area import SingleLineVimTextArea

from ._approve_options_modal_helpers import ApproveOptionsApp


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
