"""Editing the wait of a queued turn whose limit comes from its role."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.ace.tui.modals import WaitModalResult
from sase.ace.tui.models.agent import Agent
from sase.ace.tui.widgets.prompt_panel._agent_queue_field import build_queue_section
from sase.axe import run_agent_wait_slots
from tests._queue_role_weight_helpers import machine
from tests.ace.tui._agent_wait_resume_helpers import (
    FakeWaitResumeApp,
    make_waiting_agent,
)

_ASKED = "2026-07-12T12:00:00Z"
_META = {
    "agent_role": "worker",
    "queue_weight": 4.0,
    "queue_weight_explicit": True,
    "role_capacity": {"role": "worker", "queue_capacity_multiplier": 0.75},
}


@pytest.fixture
def coder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Agent:
    """Return a queued coder whose records are on disk."""
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    directory = tmp_path / ".sase/projects/proj/artifacts/ace-run" / "20240101120000"
    directory.mkdir(parents=True)
    (directory / "raw_prompt.md").write_text("Do work", "utf-8")
    (directory / "agent_meta.json").write_text(json.dumps(_META), "utf-8")
    (directory / "waiting.json").write_text(
        json.dumps(
            {
                "queue_capacity_multiplier": 0.75,
                "queue_capacity_from_role": True,
                "queue_weight": 4.0,
                "queue_weight_explicit": True,
                "slot_requested_at": _ASKED,
            }
        ),
        "utf-8",
    )
    agent = make_waiting_agent(
        artifacts_dir=str(directory),
        status="QUEUED",
        waiting_for=[],
        wait_duration=None,
        wait_until=None,
        queue_weight=4.0,
        queue_weight_explicit=True,
        slot_requested_at=_ASKED,
        runner_effective_limit=32.0,
        runner_slot_queue_position=1,
    )
    agent.set_queue_capacity(None, multiplier=0.75, role="worker")
    return agent


def _read(agent: Agent, name: str) -> dict[str, Any]:
    return json.loads((Path(agent.artifacts_dir or "") / name).read_text("utf-8"))


def _field(agent: Agent) -> str:
    section = build_queue_section(agent)
    return "" if section is None else "\n".join(line.plain for line in section.lines)


def _edit(app: FakeWaitResumeApp, agent: Agent, **result: Any) -> None:
    app._apply_wait(
        agent.artifacts_dir or "",
        agent,
        WaitModalResult(agents=[], time_token=None, **result),
    )


def test_the_modal_opens_without_a_limit_to_edit(coder: Agent) -> None:
    app = FakeWaitResumeApp()
    app.selected_agent = coder
    with (
        patch.object(app, "_visible_agent_completion_agents", return_value=[]),
        patch("sase.ace.tui.modals.WaitModal") as modal,
    ):
        app._wait_agent()
        shown = modal.call_args.kwargs
        assert shown["current_wait_runners"] is None
        assert shown["current_wait_capacity_multiplier"] is None
        coder.set_queue_capacity(None, multiplier=0.5)
        app._wait_agent()
        assert modal.call_args.kwargs["current_wait_capacity_multiplier"] == 0.5


def test_a_priority_edit_keeps_the_role_limit_through_the_next_poll(
    coder: Agent,
) -> None:
    app = FakeWaitResumeApp()
    _edit(app, coder, capacity=None, priority=3, update_priority=True)

    assert (coder.queue_capacity_multiplier, coder.queue_capacity_role) == (
        0.75,
        "worker",
    )
    assert coder.wait_priority == 3
    assert "from the worker role" in _field(coder)
    assert app.notifications[-1][0] == "Capacity wait: worker role limit, priority 3"
    marker = _read(coder, "waiting.json")
    assert marker["wait_priority"] == 3
    assert marker["queue_capacity_multiplier"] == 0.75
    assert marker["queue_capacity_from_role"] is True
    # It is still nobody's typed limit.
    assert "capacity" not in (
        Path(coder.artifacts_dir or "") / "raw_prompt.md"
    ).read_text("utf-8")
    meta = _read(coder, "agent_meta.json")
    assert meta["role_capacity"] == _META["role_capacity"]
    assert not {"queue_capacity", "queue_capacity_multiplier"} & meta.keys()

    with (
        patch(
            "sase.core.runner_slots._queue_weight._role_config",
            return_value={"worker": {"weight": 4, "capacity": "0.75x"}},
        ),
        machine(2),
    ):
        started, _ = run_agent_wait_slots._try_claim_runner_slot(
            artifacts_dir=coder.artifacts_dir or "",
            cl_name="cl",
            timestamp="20240101120000",
            directive_threshold=None,
            directive_queue_weight=4.0,
            directive_queue_weight_explicit=True,
            agent_meta=meta,
            claim=lambda: "now",
        )
    assert started is None
    polled = _read(coder, "waiting.json")
    assert polled["queue_capacity_from_role"] is True
    assert (polled["queue_capacity_multiplier"], polled["wait_priority"]) == (0.75, 3)


@pytest.mark.parametrize(
    "limit", [{"capacity": 8}, {"capacity": None, "capacity_multiplier": 0.5}]
)
def test_a_typed_limit_replaces_the_role(coder: Agent, limit: dict[str, Any]) -> None:
    _edit(FakeWaitResumeApp(), coder, **limit)

    assert coder.queue_capacity_role is None
    assert coder.queue_capacity == limit["capacity"]
    assert coder.queue_capacity_multiplier == limit.get("capacity_multiplier")
    assert "role" not in _field(coder)
    marker = _read(coder, "waiting.json")
    assert "queue_capacity_from_role" not in marker
    assert marker.get("queue_capacity") == limit["capacity"]


def test_a_failed_save_gives_the_role_its_limit_back(coder: Agent) -> None:
    app = FakeWaitResumeApp()
    completions: list[Any] = []
    with patch(
        "sase.ace.tui.actions.agent_durable.submit_agent_directive",
        side_effect=lambda *_args, **kwargs: (
            completions.append(kwargs["on_complete"]) or True
        ),
    ):
        _edit(app, coder, capacity=8)
    assert coder.queue_capacity_role is None

    class _Failed:
        collision = success = False
        message = "disk full"

    completions[0](_Failed())
    assert (coder.queue_capacity_multiplier, coder.queue_capacity_role) == (
        0.75,
        "worker",
    )
