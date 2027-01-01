"""What the custom approval panel shows for a planner with a role line."""

from __future__ import annotations

from pathlib import Path

import pytest
from textual.widgets import Static

from sase.ace.tui.modals.approve_options_modal import ApproveOptionsModal
from tests._queue_role_weight_helpers import planner, role_weights

from ._approve_options_modal_helpers import ApproveOptionsApp

LINE = {"worker": {"queue_capacity_multiplier": 0.5, "priority": 20, "weight": 3.0}}


async def _rows(modal: ApproveOptionsModal, keys: tuple[str, ...] = ("t", "e")) -> set:
    """Return the Capacity and Weight rows under each of the *keys* actions."""
    found = set()
    async with ApproveOptionsApp().run_test() as pilot:
        await pilot.app.push_screen(modal)
        await pilot.app.workers.wait_for_complete()
        for key in keys:
            await pilot.press(key)
            found.add(
                tuple(
                    str(modal.query_one(f"#approval-{row}-display", Static).render())
                    for row in ("capacity", "weight")
                )
            )
    return found


@pytest.fixture(autouse=True)
def limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 32)


@pytest.mark.parametrize(
    ("roles", "capacity", "weight"),
    [
        (LINE, "Default · 0.5x = 16 units (role line)", "Default · 3 (role line)"),
        (
            {"worker": {"queue_capacity": 6}},
            "Default · 6 (role line)",
            "Default · 4 (worker)",
        ),
        ({"worker": {"weight": 3.0}}, "Default", "Default · 3 (role line)"),
        ({"planner": {"queue_capacity": 6}}, "Default", "Default · 4 (worker)"),
        ({}, "Default", "Default · 4 (worker)"),
    ],
)
async def test_the_line_is_the_default_of_a_tale_and_of_an_epic(
    tmp_path: Path, roles: dict, capacity: str, weight: str
) -> None:
    turn = planner(tmp_path, agent_role="planner", queue_roles=roles)
    with role_weights({"worker": 4}):
        rows = await _rows(
            ApproveOptionsModal(planner_action_data={"artifacts_dir": str(turn)})
        )
    assert rows == {(capacity, weight)}


async def test_a_typed_value_replaces_the_line(tmp_path: Path) -> None:
    turn = planner(tmp_path, agent_role="planner", queue_roles=LINE)
    rows = await _rows(
        ApproveOptionsModal(
            capacity=12, weight=2, planner_action_data={"artifacts_dir": str(turn)}
        )
    )
    assert rows == {("12", "2")}


async def test_the_additional_prompt_has_the_last_word_on_a_tale(
    tmp_path: Path,
) -> None:
    turn = planner(tmp_path, agent_role="planner", queue_roles=LINE)
    data = {"artifacts_dir": str(turn)}
    line = ApproveOptionsModal(
        coder_prompt="%q(6, role=worker)", planner_action_data=data
    )
    assert await _rows(line, ("t",)) == {
        ("Default · 6 (role line)", "Default · 3 (role line)")
    }
    plain = ApproveOptionsModal(coder_prompt="%q:6", planner_action_data=data)
    assert await _rows(plain, ("t",)) == {
        ("Default · 6 (Additional prompt)", "Default · 3 (role line)")
    }
