"""The Urgency row of the custom approval panel."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from textual.widgets import Static

from sase.ace.tui.modals.approve_options_modal import (
    ApproveOptionsEditPrompt,
    ApproveOptionsModal,
    ApproveOptionsResult,
)
from sase.ace.tui.widgets.single_line_vim_text_area import SingleLineVimTextArea
from tests._queue_role_weight_helpers import planner
from tests._urgency_helpers import UrgentMachine

from ._approve_options_modal_helpers import ApproveOptionsApp

TYPED = {"urgency_level": 2, "urgency_source": "typed"}
LINE = {"worker": {"queue_capacity": 6}}


@pytest.fixture(autouse=True)
def urgent(monkeypatch: pytest.MonkeyPatch) -> UrgentMachine:
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 32)
    return UrgentMachine(monkeypatch)


def _row(modal: ApproveOptionsModal, name: str) -> str:
    return str(modal.query_one(f"#approval-{name}-display", Static).render())


async def _rows(modal: ApproveOptionsModal, *keys: str) -> list[tuple[str, str]]:
    """Return the Urgency and Capacity rows after each of *keys*."""
    found = []
    async with ApproveOptionsApp().run_test() as pilot:
        await pilot.app.push_screen(modal)
        await pilot.app.workers.wait_for_complete()
        for key in keys:
            await pilot.press(key)
            found.append((_row(modal, "urgency"), _row(modal, "capacity")))
    return found


async def test_the_default_level_says_what_it_gives() -> None:
    expected = ("U3 · Normal work · 24 units (default)", "Default · 24 units (U3)")
    assert await _rows(ApproveOptionsModal(), "a", "t", "e", "l") == [expected] * 4


async def test_the_row_starts_at_the_planners_level(tmp_path: Path) -> None:
    data = {"artifacts_dir": str(planner(tmp_path, agent_role="planner", **TYPED))}
    expected = ("U2 · Next up · 28 units (planner)", "Default · 28 units (U2)")
    modal = ApproveOptionsModal(planner_action_data=data)
    assert await _rows(modal, "t", "e") == [expected] * 2


async def test_the_additional_prompt_names_the_coders_level(tmp_path: Path) -> None:
    data = {"artifacts_dir": str(planner(tmp_path, agent_role="planner", **TYPED))}
    modal = ApproveOptionsModal(coder_prompt="%u:4 Go", planner_action_data=data)
    assert await _rows(modal, "t", "e") == [
        (
            "U4 · When there is room · 20 units (Additional prompt)",
            "Default · 20 units (U4)",
        ),
        # An epic has no additional prompt.
        ("U2 · Next up · 28 units (planner)", "Default · 28 units (U2)"),
    ]


async def test_a_role_line_keeps_its_limit_beside_the_level(tmp_path: Path) -> None:
    turn = planner(tmp_path, agent_role="planner", queue_roles=LINE, **TYPED)
    modal = ApproveOptionsModal(planner_action_data={"artifacts_dir": str(turn)})
    expected = ("U2 · Next up · 28 units (planner)", "Default · 6 (role line)")
    assert await _rows(modal, "t", "e") == [expected] * 2


async def test_the_limit_follows_the_profile(urgent: UrgentMachine) -> None:
    urgent.set_time("03:00")
    [(level, _capacity)] = await _rows(ApproveOptionsModal(), "t")
    assert level == "U3 · Normal work · 32 units (default)"


async def test_typing_a_level_moves_the_capacity_until_one_is_typed() -> None:
    async with ApproveOptionsApp().run_test() as pilot:
        done: list[Any] = []
        modal = ApproveOptionsModal(choice="epic")
        await pilot.app.push_screen(modal, done.append)
        await pilot.app.workers.wait_for_complete()
        for typed, level, capacity in (
            ("U1", "U1 · Needed today · 32 units", "Default · 32 units (U1)"),
            ("5", "U5 · Upkeep · 16 units", "Default · 16 units (U5)"),
            ("", "U3 · Normal work · 24 units (default)", "Default · 24 units (U3)"),
            ("2", "U2 · Next up · 28 units", "Default · 28 units (U2)"),
        ):
            await pilot.press("u")
            editor = pilot.app.screen.query_one(SingleLineVimTextArea)
            editor.text = typed
            await pilot.press("enter")
            await pilot.pause()
            assert (_row(modal, "urgency"), _row(modal, "capacity")) == (
                level,
                capacity,
            )
        modal._capacity = 7
        modal._update_queue_display()
        assert _row(modal, "capacity") == "7"
        await pilot.press("enter")
        await pilot.pause()
    [result] = done
    assert isinstance(result, ApproveOptionsResult)
    assert (result.urgency, result.capacity) == (2, 7)


async def test_the_editor_lists_the_levels_and_refuses_another() -> None:
    async with ApproveOptionsApp().run_test() as pilot:
        modal = ApproveOptionsModal(urgency=2)
        await pilot.app.push_screen(modal)
        await pilot.app.workers.wait_for_complete()
        await pilot.press("u")
        editor = pilot.app.screen
        hint = str(editor.query_one("#approve-urgency-hint", Static).render())
        assert "U0 · Drop everything · 48 units\nU1 · Needed today" in hint
        for bad in ("9", "two", "-1"):
            editor.query_one(SingleLineVimTextArea).text = bad
            await pilot.press("enter")
            await pilot.pause()
            error = str(editor.query_one("#approve-urgency-error", Static).render())
            assert error == f"{bad} is not one of U0, U1, U2, U3, U4, U5."
        assert modal._urgency == 2


@pytest.mark.parametrize("levels", [None, {"levels": 3}], ids=["none", "broken"])
async def test_without_levels_the_panel_has_no_such_row(
    urgent: UrgentMachine, levels: Any
) -> None:
    urgent.write(levels)
    async with ApproveOptionsApp().run_test() as pilot:
        modal = ApproveOptionsModal()
        await pilot.app.push_screen(modal)
        await pilot.app.workers.wait_for_complete()
        await pilot.press("u")
        assert pilot.app.screen is modal
        for row in ("label", "display"):
            assert not modal.query_one(f"#approval-urgency-{row}").display
        footer = str(modal.query_one("#approve-options-footer", Static).render())
        assert "Urgency" not in footer
        assert _row(modal, "capacity") == "Default"


async def test_editing_the_prompt_keeps_the_level() -> None:
    async with ApproveOptionsApp().run_test() as pilot:
        done: list[Any] = []
        await pilot.app.push_screen(ApproveOptionsModal(urgency=2), done.append)
        await pilot.press("p")
    assert isinstance(done[0], ApproveOptionsEditPrompt)
    assert done[0].urgency == 2
