"""The wait modal's urgency field, and saving a level that was picked in it."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from textual.containers import Container
from textual.widgets import Input, OptionList, Static

from sase.ace.tui.actions.agents._wait_urgency import (
    level_turn,
    load_wait_urgency_levels,
)
from sase.ace.tui.modals import WaitModalResult
from sase.ace.tui.modals.wait_modal import WaitModal
from sase.ace.tui.modals.wait_modal_urgency import (
    WaitUrgencyLevel,
    WaitUrgencyLevels,
    _validate_urgency_token,
)
from sase.ace.tui.models.agent import Agent
from tests._queue_role_weight_helpers import machine, planner, read_turn
from tests._urgency_helpers import LIMIT, Runner, UrgentMachine, busy, worker
from tests.ace.tui._agent_wait_resume_helpers import (
    FakeWaitResumeApp,
    make_waiting_agent,
)
from tests.ace.tui._wait_modal_helpers import WaitModalTestApp, candidate

LEVELS = WaitUrgencyLevels(
    (
        WaitUrgencyLevel(0, "Drop everything.", 48, 1),
        WaitUrgencyLevel(2, "Next up.", 28, 8),
        WaitUrgencyLevel(3, "Normal work.", 24, 10, covers_turn=False),
    ),
    "active",
)


def _modal(
    loader: Callable[[], WaitUrgencyLevels] | None = lambda: LEVELS, **kwargs: Any
) -> WaitModal:
    return WaitModal(
        urgency_loader=loader, runner_effective_limit=float(LIMIT), **kwargs
    )


async def _loaded(modal: WaitModal, pilot: Any) -> None:
    if modal._urgency_worker is not None:
        await modal._urgency_worker.wait()
    await pilot.pause()


def _text(modal: WaitModal, name: str) -> str:
    return str(modal.query_one(f"#{name}-preview", Static).render())


def _field(modal: WaitModal, name: str) -> Input:
    return modal.query_one(f"#{name}-input", Input)


# -- the field ----------------------------------------------------------------


def _no_levels() -> WaitUrgencyLevels:
    return WaitUrgencyLevels()


def _broken() -> WaitUrgencyLevels:
    raise OSError("no config")


@pytest.mark.parametrize("loader", [None, _no_levels, _broken])
async def test_without_levels_the_modal_is_as_before(
    loader: Callable[[], WaitUrgencyLevels] | None,
) -> None:
    app = WaitModalTestApp()
    results: list[WaitModalResult | None] = []
    async with app.run_test(size=(100, 50)) as pilot:
        modal = _modal(loader, current_urgency=2, current_wait_priority=20)
        app.push_screen(modal, results.append)
        await pilot.pause()
        await _loaded(modal, pilot)
        assert not modal.query_one("#urgency-section", Container).display
        # Moving between the fields skips the hidden one.
        _field(modal, "time").focus()
        await pilot.press("ctrl+j")
        assert modal.focused is _field(modal, "capacity")
        await pilot.press("ctrl+k")
        assert modal.focused is _field(modal, "time")
        await pilot.press("enter")
    (result,) = results
    assert result is not None
    assert not result.update_urgency and not result.urgency_only


async def test_the_list_describes_each_level_and_opens_on_focus() -> None:
    app = WaitModalTestApp()
    async with app.run_test(size=(100, 50)) as pilot:
        modal = _modal(current_urgency=2, candidates=[candidate("planner")])
        app.push_screen(modal)
        await pilot.pause()
        await _loaded(modal, pilot)
        levels = modal.query_one("#urgency-completion", OptionList)
        assert modal.query_one("#urgency-section", Container).display
        assert not levels.display
        assert _text(modal, "urgency") == "Next up: 28 units · p8 in Active"
        assert _text(modal, "capacity") == "from U2: 28 units"
        assert _text(modal, "priority") == "from U2: 8"

        _field(modal, "time").focus()
        await pilot.press("ctrl+j")
        assert modal.focused is _field(modal, "urgency")
        assert levels.display
        assert not modal.query_one("#agent-completion", OptionList).display
        assert levels.highlighted == 1
        rows = [
            " ".join(str(levels.get_option_at_index(index).prompt).split())
            for index in range(levels.option_count)
        ]
        assert rows == [
            "U0 48 units · p1 Drop everything.",
            "U2 28 units · p8 Next up.",
            "U3 24 units · p10 Normal work.",
        ]


async def test_picking_a_level_clears_a_typed_limit_and_priority() -> None:
    app = WaitModalTestApp()
    results: list[WaitModalResult | None] = []
    async with app.run_test(size=(100, 50)) as pilot:
        modal = _modal(current_wait_runners=8, current_wait_priority=20)
        app.push_screen(modal, results.append)
        await pilot.pause()
        await _loaded(modal, pilot)
        _field(modal, "urgency").focus()
        await pilot.pause()
        await pilot.press("ctrl+n", "tab")
        await pilot.pause()
        assert _field(modal, "urgency").value == "2"
        assert _field(modal, "capacity").value == ""
        assert _field(modal, "priority").value == ""
        await pilot.press("enter")
    (result,) = results
    assert result is not None
    assert (result.urgency, result.update_urgency) == (2, True)
    assert (result.capacity, result.priority) == (None, None)
    assert result.urgency_only


async def test_a_limit_typed_after_the_level_is_kept() -> None:
    app = WaitModalTestApp()
    results: list[WaitModalResult | None] = []
    async with app.run_test(size=(100, 50)) as pilot:
        modal = _modal(current_wait_runners=8)
        app.push_screen(modal, results.append)
        await pilot.pause()
        await _loaded(modal, pilot)
        _field(modal, "urgency").focus()
        await pilot.press("u", "2")
        await pilot.pause()
        _field(modal, "capacity").value = "10"
        await pilot.press("enter")
    (result,) = results
    assert result is not None
    assert (result.urgency, result.capacity) == (2, 10)
    assert not result.urgency_only


async def test_clearing_the_field_removes_the_level_and_keeps_the_rest() -> None:
    app = WaitModalTestApp()
    results: list[WaitModalResult | None] = []
    async with app.run_test(size=(100, 50)) as pilot:
        modal = _modal(current_urgency=2, current_wait_runners=8)
        app.push_screen(modal, results.append)
        await pilot.pause()
        await _loaded(modal, pilot)
        _field(modal, "urgency").value = ""
        await pilot.pause()
        assert _field(modal, "capacity").value == "8"
        await pilot.press("enter")
    (result,) = results
    assert result is not None
    assert (result.urgency, result.update_urgency) == (None, True)
    assert result.urgency_only and not result.run_now


async def test_an_unknown_level_keeps_the_modal_open() -> None:
    app = WaitModalTestApp()
    results: list[WaitModalResult | None] = []
    async with app.run_test(size=(100, 50)) as pilot:
        modal = _modal()
        app.push_screen(modal, results.append)
        await pilot.pause()
        await _loaded(modal, pilot)
        _field(modal, "urgency").value = "7"
        await pilot.press("enter")
        await pilot.pause()
        assert results == []
        assert modal.focused is _field(modal, "urgency")
        assert _text(modal, "urgency") == "not a level here; pick one of 0, 2, 3"


def test_a_level_for_later_turns_says_so() -> None:
    assert _validate_urgency_token("U3", LEVELS).message == (
        "Normal work: 24 units · p10 in Active, for its worker turns"
    )
    assert not _validate_urgency_token("two", LEVELS).valid
    assert _validate_urgency_token(" ", LEVELS).level is None


# -- the levels that it offers ------------------------------------------------


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    UrgentMachine(monkeypatch)
    return tmp_path / ".sase"


def test_the_levels_come_with_todays_numbers_for_the_agent(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del home
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: LIMIT)
    coder = make_waiting_agent(
        agent_role="worker", queue_weight=4.0, queue_weight_explicit=True
    )
    levels = load_wait_urgency_levels(coder)
    planning = load_wait_urgency_levels(make_waiting_agent(agent_role="planner"))
    assert levels.profile == "active"
    assert [(item.level, item.limit, item.priority) for item in levels.levels] == [
        (0, 48, 1),
        (1, 32, 5),
        (2, 28, 8),
        (3, 24, 10),
        (4, 20, 20),
        (5, 16, 30),
    ]
    assert all(item.covers_turn for item in levels.levels)
    assert [item.covers_turn for item in planning.levels] == [True] + [False] * 5


def test_a_machine_without_levels_offers_none(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del home
    UrgentMachine(monkeypatch).write(None)
    assert load_wait_urgency_levels(make_waiting_agent()) == WaitUrgencyLevels()


# -- saving -------------------------------------------------------------------


def _pick(app: FakeWaitResumeApp, agent: Agent, level: int | None) -> None:
    """Answer the open wait modal with only *level* changed."""
    app.selected_agent = agent
    app._visible_agent_completion_agents = lambda: []  # type: ignore[method-assign]
    app._wait_agent()
    _modal_screen, answer = app.pushed_screens[-1]
    answer(  # type: ignore[operator]
        WaitModalResult(
            agents=[],
            time_token=None,
            urgency=level,
            update_urgency=True,
            urgency_only=True,
        )
    )


def test_a_queued_agent_starts_by_the_picked_level(home: Path) -> None:
    busy(home, 48)
    turn = Runner(worker(home))
    (turn.path / "raw_prompt.md").write_text("Do work", "utf-8")
    with machine(LIMIT):
        assert not turn.poll()
    agent = make_waiting_agent(
        artifacts_dir=str(turn.path),
        status="QUEUED",
        waiting_for=[],
        wait_duration=None,
        wait_until=None,
        slot_requested_at=turn.marker()["slot_requested_at"],
        runner_effective_limit=float(LIMIT),
    )
    agent.set_queue_capacity(24, explicit=True, urgency_level=3, bounded=True)
    app = FakeWaitResumeApp()
    _pick(app, agent, 1)

    assert (agent.urgency_level, agent.urgency_source) == (1, "typed")
    assert agent.queue_capacity_urgency == 1
    assert app.notifications == [("Urgency: U1", "information")]
    with machine(LIMIT):
        assert not turn.poll()
    assert turn.admission_limit() == 32
    assert read_turn(turn.path)["urgency_level"] == 1


def test_a_running_planner_goes_on_and_its_later_turns_follow(home: Path) -> None:
    path = planner(home, "20261229120300", name="plan")
    agent = make_waiting_agent(
        artifacts_dir=str(path),
        status="RUNNING",
        waiting_for=[],
        wait_duration=None,
        wait_until=None,
        agent_role="planner",
    )
    app = FakeWaitResumeApp()
    _pick(app, agent, 2)
    assert app.killed_agents == [] and app.launch_prompts == []
    meta = read_turn(path)
    assert (meta["urgency_level"], meta["urgency_picked"]) == (2, True)
    assert not (path / "waiting.json").exists()

    _pick(app, agent, None)
    assert agent.urgency_level is None
    assert "urgency_level" not in read_turn(path)
    assert app.notifications[-1][0] == "Urgency: no level of its own"


def test_a_level_and_a_wait_are_saved_together(tmp_path: Path, home: Path) -> None:
    del home
    directory = tmp_path / "turn"
    directory.mkdir()
    (directory / "agent_meta.json").write_text("{}", "utf-8")
    (directory / "raw_prompt.md").write_text("Do work", "utf-8")
    (directory / "waiting.json").write_text('{"waiting_for": ["old_dep"]}', "utf-8")
    agent = make_waiting_agent(artifacts_dir=str(directory))
    FakeWaitResumeApp()._apply_wait(
        str(directory),
        agent,
        WaitModalResult(
            agents=["other"], time_token=None, urgency=2, update_urgency=True
        ),
    )
    assert agent.urgency_level == 2 and agent.waiting_for == ["other"]
    assert json.loads((directory / "agent_meta.json").read_text())["urgency_level"] == 2
    prompt = (directory / "raw_prompt.md").read_text("utf-8")
    assert "%urgency:2" in prompt and "%wait(other)" in prompt


def test_the_level_goes_to_the_turn_that_runs_now() -> None:
    plain = make_waiting_agent(status="RUNNING")
    assert level_turn(plain) is plain
    turn = make_waiting_agent(status="QUEUED")
    row = make_waiting_agent(status="QUEUED", wait_display_source=turn)
    assert level_turn(row) is turn
