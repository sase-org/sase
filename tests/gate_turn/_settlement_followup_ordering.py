"""Settlement ordering and terminal state behavior tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase.gate_turn.settlement import settle_gate_turn
from sase.gate_turn.store import read_gate_turn_marker
from sase.notification_gates.executor import execute_gate_selection
from sase.notification_gates.service import create_gate
from sase.turns.followup import FollowupLaunchResult
from tests.gate_turn._settlement_followup_helpers import (
    DEFAULT_TURN,
    FAILED_BRANCH_TURN,
    gate_spec,
    make_gate_turn_member,
)
from tests.gate_turn._settlement_followup_test_helpers import (
    fake_launcher,
    write_response,
)


def test_launcher_only_runs_after_the_turn_is_terminal_and_indexed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_id = "reclaim-order"
    gate = create_gate(gate_spec(request_id, turn=DEFAULT_TURN))
    artifacts_dir = make_gate_turn_member(
        request_id, gate.bundle_path, turn=DEFAULT_TURN
    )
    execute_gate_selection(gate.bundle_path, ["cleanup"], {}, source="test")
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None

    observed: dict[str, Any] = {}

    def observing_launcher(
        called_artifacts_dir: str, meta: dict[str, Any], **kwargs: Any
    ) -> FollowupLaunchResult:
        del kwargs
        observed["done_exists"] = (Path(called_artifacts_dir) / "done.json").exists()
        observed["decision_exists"] = (
            Path(called_artifacts_dir) / "gate_decision.md"
        ).exists()
        on_disk = json.loads(
            (Path(called_artifacts_dir) / "agent_meta.json").read_text()
        )
        observed["gate_state"] = on_disk["gate_state"]
        observed["chat_path"] = on_disk.get("chat_path")
        return FollowupLaunchResult(launched=True, agent_name="lane--1")

    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.launch_gate_followup_agent", observing_launcher
    )

    settle_gate_turn(record, gate_state="answered", reason="gate answered")

    assert observed["done_exists"] is True
    assert observed["decision_exists"] is True
    assert observed["gate_state"] == "answered"
    assert observed["chat_path"]


def test_refresh_pulse_runs_before_followup_launch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_id = "pulse-before-launch"
    gate = create_gate(gate_spec(request_id, turn=DEFAULT_TURN))
    artifacts_dir = make_gate_turn_member(
        request_id, gate.bundle_path, turn=DEFAULT_TURN
    )
    execute_gate_selection(gate.bundle_path, ["cleanup"], {}, source="test")
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None

    order: list[str] = []

    def pulse(project_name: str | None) -> None:
        del project_name
        order.append("pulse")

    def launcher(
        called_artifacts_dir: str, meta: dict[str, Any], **kwargs: Any
    ) -> FollowupLaunchResult:
        del called_artifacts_dir, meta, kwargs
        order.append("launch")
        return FollowupLaunchResult(launched=True, agent_name="lane--1")

    monkeypatch.setattr("sase.gate_turn.settlement.touch_turn_refresh_pulse", pulse)
    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.launch_gate_followup_agent", launcher
    )

    settle_gate_turn(record, gate_state="answered", reason="gate answered")

    assert order[0] == "pulse"
    assert "launch" in order
    assert order.index("pulse") < order.index("launch")


def test_timeout_with_no_timeout_branch_launches_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell: dict[str, Any] = {"next": {"prompt": "answered-only prompt"}}
    request_id = "reclaim-timeout-unmapped"
    gate = create_gate(gate_spec(request_id, turn=shell))
    artifacts_dir = make_gate_turn_member(request_id, gate.bundle_path, turn=shell)
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None

    calls: list[str] = []

    def launch_timeout_unmapped(*args: Any, **kwargs: Any) -> FollowupLaunchResult:
        del args, kwargs
        calls.append("called")
        return FollowupLaunchResult(launched=True)

    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.launch_gate_followup_agent",
        launch_timeout_unmapped,
    )

    settled = settle_gate_turn(record, gate_state="timeout", reason="gate timed out")

    assert settled.gate_state == "timeout"
    assert calls == []
    meta = json.loads((Path(artifacts_dir) / "agent_meta.json").read_text())
    assert "gate_next_action" not in meta


def test_timeout_with_a_timeout_branch_launches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell: dict[str, Any] = {"branches": {"timeout": {"prompt": "handle the timeout"}}}
    request_id = "reclaim-timeout-mapped"
    gate = create_gate(gate_spec(request_id, turn=shell))
    artifacts_dir = make_gate_turn_member(request_id, gate.bundle_path, turn=shell)
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None

    calls: list[str] = []

    def launch_timeout_mapped(*args: Any, **kwargs: Any) -> FollowupLaunchResult:
        del args, kwargs
        calls.append("called")
        return FollowupLaunchResult(launched=True, agent_name="lane--1")

    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.launch_gate_followup_agent",
        launch_timeout_mapped,
    )

    settled = settle_gate_turn(record, gate_state="timeout", reason="gate timed out")

    assert settled.gate_state == "timeout"
    assert calls == ["called"]
    meta = json.loads((Path(artifacts_dir) / "agent_meta.json").read_text())
    assert meta["gate_next_action"] == "handle the timeout"


def test_failed_settlement_launches_the_declared_failed_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_id = "settle-failed-branch"
    gate = create_gate(gate_spec(request_id, turn=FAILED_BRANCH_TURN))
    artifacts_dir = make_gate_turn_member(
        request_id, gate.bundle_path, turn=FAILED_BRANCH_TURN
    )
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None
    launched: list[tuple[str, str]] = []

    def launcher(
        called_artifacts_dir: str, meta: dict[str, Any], **kwargs: Any
    ) -> FollowupLaunchResult:
        launched.append((kwargs["gate_state"], kwargs["reason"]))
        return fake_launcher(called_artifacts_dir, meta)

    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.launch_gate_followup_agent", launcher
    )

    settled = settle_gate_turn(
        record, gate_state="failed", reason="command_failed: exit status 7"
    )
    again = settle_gate_turn(
        settled, gate_state="failed", reason="command_failed: exit status 7"
    )

    assert settled.gate_state == "failed"
    assert again.gate_state == "failed"
    assert launched == [("failed", "command_failed: exit status 7")]
    meta = json.loads((Path(artifacts_dir) / "agent_meta.json").read_text())
    assert meta["gate_next_action"] == "Repair the failed cleanup."
    assert meta["gate_stop_status"] == "FAILED"


def test_stale_revalidation_settles_and_launches_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_id = "settle-failed-stale"
    gate = create_gate(gate_spec(request_id, turn=FAILED_BRANCH_TURN))
    artifacts_dir = make_gate_turn_member(
        request_id, gate.bundle_path, turn=FAILED_BRANCH_TURN
    )
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None
    before = (Path(artifacts_dir) / "agent_meta.json").read_text()
    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.launch_gate_followup_agent",
        lambda *a, **k: pytest.fail("stale evidence must not launch"),
    )

    returned = settle_gate_turn(
        record, gate_state="failed", reason="stale", revalidate=lambda: False
    )

    assert returned.gate_state == "pending"
    assert (Path(artifacts_dir) / "agent_meta.json").read_text() == before
    assert not (Path(artifacts_dir) / "done.json").exists()


def test_unparseable_turn_block_records_followup_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_id = "reclaim-bad-shell"
    gate = create_gate(gate_spec(request_id, turn=DEFAULT_TURN))
    artifacts_dir = make_gate_turn_member(
        request_id, gate.bundle_path, turn=DEFAULT_TURN
    )
    write_response(gate.bundle_path, ("cleanup",), result={"status": "ok"})
    request = json.loads(gate.request_path.read_text(encoding="utf-8"))
    request["turn"]["branches"] = {
        "unknown": {"prompt": "this branch cannot parse at settlement"}
    }
    gate.request_path.write_text(
        json.dumps(request, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None

    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.launch_gate_followup_agent",
        lambda *a, **k: pytest.fail("unparseable shell must not launch"),
    )

    settle_gate_turn(record, gate_state="answered", reason="gate answered")

    meta = json.loads((Path(artifacts_dir) / "agent_meta.json").read_text())
    done = json.loads((Path(artifacts_dir) / "done.json").read_text())
    from sase.gate_turn._settlement_support import SHELL_PARSE_FOLLOWUP_ERROR

    expected = SHELL_PARSE_FOLLOWUP_ERROR
    assert meta["gate_followup_error"] == expected
    assert done["gate_followup_error"] == expected
    assert "gate_next_action" not in meta
