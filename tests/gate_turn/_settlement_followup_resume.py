"""Settlement resume and creator-live behavior tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase.gate_turn.claims import GATE_WORKSPACE_CLAIM_WORKFLOW
from sase.gate_turn.settlement import settle_gate_turn
from sase.gate_turn.store import read_gate_turn_marker
from sase.notification_gates.executor import execute_gate_selection
from sase.notification_gates.service import create_gate
from sase.running_field import WorkspaceClaim, get_claimed_workspaces
from sase.turns.followup import FollowupLaunchResult
from tests.gate_turn._settlement_followup_helpers import (
    DEFAULT_TURN,
    gate_spec,
    make_gate_turn_member,
)
from tests.gate_turn._settlement_followup_test_helpers import fake_launcher


def test_second_settle_without_resume_does_not_relaunch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_id = "settle-once"
    gate = create_gate(gate_spec(request_id, turn=DEFAULT_TURN))
    artifacts_dir = make_gate_turn_member(
        request_id, gate.bundle_path, turn=DEFAULT_TURN
    )
    execute_gate_selection(gate.bundle_path, ["cleanup"], {}, source="test")
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None
    calls: list[str] = []

    def counting_launcher(*args: Any, **kwargs: Any) -> FollowupLaunchResult:
        del kwargs
        calls.append("called")
        return fake_launcher(*args)

    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.launch_gate_followup_agent", counting_launcher
    )

    settle_gate_turn(record, gate_state="answered", reason="gate answered")
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None
    settle_gate_turn(record, gate_state="answered", reason="gate answered")

    assert calls == ["called"]


def test_resume_recovers_incomplete_terminal_handoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_id = "resume-incomplete"
    gate = create_gate(gate_spec(request_id, turn=DEFAULT_TURN))
    artifacts_dir = make_gate_turn_member(
        request_id, gate.bundle_path, turn=DEFAULT_TURN
    )
    execute_gate_selection(gate.bundle_path, ["cleanup"], {}, source="test")
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None

    def exploding_launcher(*args: Any, **kwargs: Any) -> FollowupLaunchResult:
        del args, kwargs
        raise RuntimeError("spawn failed")

    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.launch_gate_followup_agent", exploding_launcher
    )
    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.notify_handoff_failure",
        lambda *a, **k: None,
    )
    settle_gate_turn(record, gate_state="answered", reason="gate answered")

    calls: list[str] = []

    def recovering_launcher(*args: Any, **kwargs: Any) -> FollowupLaunchResult:
        del kwargs
        calls.append("resumed")
        return fake_launcher(*args)

    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.launch_gate_followup_agent", recovering_launcher
    )
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None
    settle_gate_turn(record, gate_state="answered", reason="gate answered", resume=True)

    assert calls == ["resumed"]
    meta = json.loads((Path(artifacts_dir) / "agent_meta.json").read_text())
    assert meta["gate_followup_outcome"] == "launched"
    assert meta["gate_followup_agent"] == "lane--1"


def test_resume_after_successful_launch_is_noop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_id = "resume-noop"
    gate = create_gate(gate_spec(request_id, turn=DEFAULT_TURN))
    artifacts_dir = make_gate_turn_member(
        request_id, gate.bundle_path, turn=DEFAULT_TURN
    )
    execute_gate_selection(gate.bundle_path, ["cleanup"], {}, source="test")
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None
    calls: list[str] = []

    def counting_launcher(*args: Any, **kwargs: Any) -> FollowupLaunchResult:
        del kwargs
        calls.append("called")
        return fake_launcher(*args)

    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.launch_gate_followup_agent", counting_launcher
    )
    settle_gate_turn(record, gate_state="answered", reason="gate answered")
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None
    settle_gate_turn(record, gate_state="answered", reason="gate answered", resume=True)
    assert calls == ["called"]


def test_creator_live_suppresses_launch_and_stashes_the_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_id = "reclaim-auto"
    gate = create_gate(gate_spec(request_id, turn=DEFAULT_TURN))
    artifacts_dir = make_gate_turn_member(
        request_id, gate.bundle_path, turn=DEFAULT_TURN
    )
    execute_gate_selection(gate.bundle_path, ["cleanup"], {}, source="test")
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None

    def failing_launcher(*args: Any, **kwargs: Any) -> FollowupLaunchResult:
        raise AssertionError("launch must not run when creator_live=True")

    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.launch_gate_followup_agent", failing_launcher
    )

    settled = settle_gate_turn(
        record, gate_state="answered", reason="auto-resolved", creator_live=True
    )

    assert settled.gate_state == "answered"
    meta = json.loads((Path(artifacts_dir) / "agent_meta.json").read_text())
    assert meta["gate_followup_outcome"] == "suppressed"
    prompt_path = Path(meta["gate_followup_prompt_path"])
    assert prompt_path.exists()
    assert "Verify the cleanup landed." in prompt_path.read_text(encoding="utf-8")
    assert "gate_followup_agent" not in meta
    assert "gate_followup_error" not in meta


def test_creator_live_leaves_the_workspace_claim_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.monitor._fixtures import write_project_file

    project_file = write_project_file(
        "proj",
        running_claims=[
            WorkspaceClaim(3, GATE_WORKSPACE_CLAIM_WORKFLOW, "lane", pid=1234)
        ],
    )
    request_id = "reclaim-auto-claim"
    gate = create_gate(gate_spec(request_id, turn=DEFAULT_TURN))
    artifacts_dir = make_gate_turn_member(
        request_id, gate.bundle_path, turn=DEFAULT_TURN, workspace_num=3
    )
    from sase.axe.run_agent_helpers_artifacts import update_meta_field

    update_meta_field(artifacts_dir, "workspace_num", 3)
    execute_gate_selection(gate.bundle_path, ["cleanup"], {}, source="test")
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None

    def failing_launcher(*args: Any, **kwargs: Any) -> FollowupLaunchResult:
        raise AssertionError("launch must not run when creator_live=True")

    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.launch_gate_followup_agent", failing_launcher
    )

    settle_gate_turn(
        record, gate_state="answered", reason="auto-resolved", creator_live=True
    )

    claims = get_claimed_workspaces(project_file)
    assert any(
        claim.workspace_num == 3
        and claim.workflow == GATE_WORKSPACE_CLAIM_WORKFLOW
        and claim.pid == 1234
        for claim in claims
    )


def test_done_marker_carries_the_followup_outcome_and_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_id = "reclaim-done"
    gate = create_gate(gate_spec(request_id, turn=DEFAULT_TURN))
    artifacts_dir = make_gate_turn_member(
        request_id, gate.bundle_path, turn=DEFAULT_TURN
    )
    execute_gate_selection(gate.bundle_path, ["cleanup"], {}, source="test")
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None

    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.launch_gate_followup_agent", fake_launcher
    )

    settle_gate_turn(record, gate_state="answered", reason="gate answered")

    done = json.loads((Path(artifacts_dir) / "done.json").read_text())
    assert done["gate_followup_outcome"] == "launched"
    assert done["gate_followup_agent"] == "lane--1"
