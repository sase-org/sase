"""Editing the wait of a queued turn whose limit comes from its urgency level."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.ace.tui.modals import WaitModalResult
from sase.ace.tui.models.agent import Agent
from tests._queue_role_weight_helpers import machine
from tests._urgency_helpers import LIMIT, Runner, UrgentMachine, busy, worker
from tests.ace.tui._agent_wait_resume_helpers import (
    FakeWaitResumeApp,
    make_waiting_agent,
)


@pytest.fixture
def turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Runner:
    """Return a queued U3 worker whose records are on disk."""
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    UrgentMachine(monkeypatch)
    home = tmp_path / ".sase"
    busy(home, 48)
    runner = Runner(worker(home))
    (runner.path / "raw_prompt.md").write_text("Do work", "utf-8")
    with machine(LIMIT):
        assert not runner.poll()
    return runner


@pytest.fixture
def row(turn: Runner) -> Agent:
    agent = make_waiting_agent(
        artifacts_dir=str(turn.path),
        status="QUEUED",
        waiting_for=[],
        wait_duration=None,
        wait_until=None,
        slot_requested_at=turn.marker()["slot_requested_at"],
        runner_effective_limit=float(LIMIT),
        wait_priority=10,
        wait_priority_urgency=3,
    )
    agent.set_queue_capacity(24, explicit=True, urgency_level=3, bounded=True)
    return agent


def _edit(app: FakeWaitResumeApp, agent: Agent, **result: Any) -> None:
    app._apply_wait(
        agent.artifacts_dir or "",
        agent,
        WaitModalResult(agents=[], time_token=None, **result),
    )


def test_the_modal_opens_without_a_limit_to_edit(row: Agent) -> None:
    app = FakeWaitResumeApp()
    app.selected_agent = row
    with (
        patch.object(app, "_visible_agent_completion_agents", return_value=[]),
        patch("sase.ace.tui.modals.WaitModal") as modal,
    ):
        app._wait_agent()
    assert modal.call_args.kwargs["current_wait_runners"] is None
    assert modal.call_args.kwargs["current_wait_capacity_multiplier"] is None


def test_a_priority_edit_keeps_the_levels_limit_through_the_next_poll(
    turn: Runner, row: Agent
) -> None:
    app = FakeWaitResumeApp()
    _edit(app, row, capacity=None, priority=3, update_priority=True)

    assert (row.queue_capacity, row.queue_capacity_urgency) == (24, 3)
    assert (row.wait_priority, row.wait_priority_urgency) == (3, None)
    assert app.notifications[-1][0] == (
        "Capacity wait: urgency level 3 limit, priority 3"
    )
    with machine(LIMIT):
        assert not turn.poll()
    marker = turn.marker()
    assert marker["urgency_capacity"] is True
    assert "urgency_priority" not in marker
    assert (marker["queue_capacity"], marker["wait_priority"]) == (24, 3)


def test_a_typed_limit_replaces_the_level(turn: Runner, row: Agent) -> None:
    _edit(FakeWaitResumeApp(), row, capacity=8)

    assert (row.queue_capacity, row.queue_capacity_urgency) == (8, None)
    assert row.queue_limit_is_typed and not row.queue_capacity_bounded
    assert "urgency_capacity" not in turn.marker()
    with machine(LIMIT):
        assert not turn.poll()
    marker = turn.marker()
    assert "urgency_capacity" not in marker
    assert marker["queue_capacity"] == 8
    # The level still supplies what nobody typed.
    assert (marker["urgency_priority"], marker["wait_priority"]) == (True, 10)
    assert turn.admission_limit() == 8


def test_a_failed_save_gives_the_level_its_values_back(row: Agent) -> None:
    completions: list[Any] = []
    with patch(
        "sase.ace.tui.actions.agent_durable.submit_agent_directive",
        side_effect=lambda *_args, **kwargs: (
            completions.append(kwargs["on_complete"]) or True
        ),
    ):
        _edit(FakeWaitResumeApp(), row, capacity=8, priority=3, update_priority=True)
    assert row.queue_capacity_urgency is None

    class _Failed:
        collision = success = False
        message = "disk full"

    completions[0](_Failed())
    assert (row.queue_capacity, row.queue_capacity_urgency) == (24, 3)
    assert row.queue_capacity_bounded
    assert (row.wait_priority, row.wait_priority_urgency) == (10, 3)
    assert json.loads(
        (Path(row.artifacts_dir or "") / "waiting.json").read_text("utf-8")
    )["urgency_capacity"]
