"""Plan and followup launch wiring tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase.agent.launch_types import AgentLaunchResult
from sase.core.paths import sase_projects_dir
from sase.core.wait_dependency_resolution import (
    build_wait_dependency_index,
    dependency_resolution_status,
)
import sase.gate_turn.followup as followup_module
import sase.gate_turn.handoff as handoff_module
from sase.gate_turn.settlement import settle_gate_turn
from sase.gate_turn.store import read_gate_turn_marker
from sase.notification_gates.executor import execute_gate_selection
from sase.notification_gates.service import create_gate
from sase.plan_chain import PLAN_CHAIN_CODER_SUFFIX
from sase.plan_gate import build_plan_approval_gate_spec
from sase.plan_gate_turn.create import plan_gate_turn_block
from sase.turns.followup import FollowupLaunchResult
from tests._plan_gate_fixtures import write_plan
from tests.gate_turn._settlement_followup_helpers import (
    DEFAULT_TURN,
    gate_spec,
    make_gate_turn_member,
)
from tests.gate_turn._settlement_followup_test_helpers import (
    fake_launcher,
    write_response,
)
from tests.monitor._fixtures import record_from_disk
from tests.plan_validation_helpers import VALID_TALE_PLAN


def test_tale_approve_commit_settlement_launches_coder_followup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_id = "tale-followup"
    plan = write_plan(tmp_path, "tale.md", VALID_TALE_PLAN)
    spec = build_plan_approval_gate_spec(
        plan,
        request_id,
        auto_enabled=False,
        auto_argument=None,
        agent_name="lane--plan",
        agent_model="gpt-5",
        agent_llm_provider="openai",
        agent_runtime="1m",
        agent_vcs_tag=None,
    )
    shell = plan_gate_turn_block("tale")
    spec["shell"] = shell
    gate = create_gate(spec)
    artifacts_dir = make_gate_turn_member(
        request_id,
        gate.bundle_path,
        turn=shell,
        branches=(("approve", "commit"), ("reject",), ("feedback",)),
        gate_kind="plan",
        label="Tale plan approval",
    )
    write_response(
        gate.bundle_path,
        ("approve", "commit"),
        result={"action": "approve", "commit_plan": True, "run_coder": True},
    )
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None

    observed: dict[str, Any] = {}

    def observing_launcher(
        called_artifacts_dir: str, meta: dict[str, Any], **kwargs: Any
    ) -> FollowupLaunchResult:
        observed["policy"] = kwargs["policy"]
        on_disk_meta = json.loads(
            (Path(called_artifacts_dir) / "agent_meta.json").read_text()
        )
        on_disk_done = json.loads(
            (Path(called_artifacts_dir) / "done.json").read_text()
        )
        observed["meta_outcome"] = on_disk_meta.get("gate_followup_outcome")
        observed["done_outcome"] = on_disk_done.get("gate_followup_outcome")
        observed["attempt_live"] = on_disk_meta.get("gate_followup_attempt_live")
        observed["attempt_stage"] = on_disk_meta.get("gate_followup_attempt_stage")
        index = build_wait_dependency_index("proj", projects_root=sase_projects_dir())
        session = index.agent_session_candidate("lane")
        observed["session_resolved"] = session.is_resolved if session else None
        observed["wait_resolved"] = dependency_resolution_status(
            index, ["lane"]
        ).resolved
        return fake_launcher(called_artifacts_dir, meta, **kwargs)

    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.launch_gate_followup_agent", observing_launcher
    )

    settle_gate_turn(record, gate_state="answered", reason="plan approval answered")

    policy = observed["policy"]
    assert policy.suffix == PLAN_CHAIN_CODER_SUFFIX
    assert policy.role == "code"
    assert policy.raw_prompt is True
    meta = json.loads((Path(artifacts_dir) / "agent_meta.json").read_text())
    assert meta["gate_next_action"] == "Implement the approved plan."
    assert meta["gate_next_fork"] == "none"
    assert meta["gate_next_suffix"] == PLAN_CHAIN_CODER_SUFFIX
    assert meta["gate_next_role"] == "code"
    assert meta["gate_next_raw_prompt"] is True
    assert meta["gate_stop_status"] == "TALE APPROVED"
    assert meta["gate_accent"] == "#00D7D7"
    assert meta["gate_followup_outcome"] == "launched"
    assert meta["gate_followup_agent"] == "lane--1"
    assert observed["meta_outcome"] is None
    assert observed["done_outcome"] is None
    assert observed["attempt_live"] is True
    assert observed["attempt_stage"] == "launching"
    assert observed["session_resolved"] is False
    assert observed["wait_resolved"] is False


def test_deferred_fallback_outcome_is_written_after_launch_without_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_id = "deferred-outcome-fallback"
    gate = create_gate(gate_spec(request_id, turn=DEFAULT_TURN))
    artifacts_dir = make_gate_turn_member(
        request_id, gate.bundle_path, turn=DEFAULT_TURN
    )
    execute_gate_selection(gate.bundle_path, ["cleanup"], {}, source="test")
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None

    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.settle_turn_claim_and_followup",
        lambda *args, **kwargs: None,
    )

    settle_gate_turn(record, gate_state="answered", reason="gate answered")

    meta = json.loads((Path(artifacts_dir) / "agent_meta.json").read_text())
    done = json.loads((Path(artifacts_dir) / "done.json").read_text())
    assert meta["gate_followup_outcome"] == "failed"
    assert done["gate_followup_outcome"] == "failed"


def test_suffixless_gate_spawns_after_ignoring_completed_code_creator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_id = "suffixless-stale-creator"
    gate = create_gate(gate_spec(request_id, turn=DEFAULT_TURN))
    artifacts_dir = make_gate_turn_member(
        request_id,
        gate.bundle_path,
        turn=DEFAULT_TURN,
        creator_agent="lane--code",
    )
    execute_gate_selection(gate.bundle_path, ["cleanup"], {}, source="test")
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None

    creator_timestamp = "20260812120000"
    creator_dir = (
        sase_projects_dir()
        / "proj"
        / "artifacts"
        / "ace-run"
        / creator_timestamp[:6]
        / creator_timestamp[6:8]
        / creator_timestamp
    )
    creator_dir.mkdir(parents=True)
    (creator_dir / "agent_meta.json").write_text(
        json.dumps({"name": "lane--code", "agent_session": "lane"}),
        encoding="utf-8",
    )
    (creator_dir / "done.json").write_text("{}", encoding="utf-8")
    creator = record_from_disk(creator_dir)
    gate_member = record_from_disk(artifacts_dir)
    monkeypatch.setattr(
        handoff_module,
        "_agent_session_records",
        lambda project_name, agent_session: [creator, gate_member],
    )

    spawned: list[dict[str, Any]] = []

    def spawn_successor(**kwargs: Any) -> AgentLaunchResult:
        spawned.append(kwargs)
        return AgentLaunchResult(
            pid=999999,
            workspace_num=int(kwargs["workspace_num"]),
            workspace_dir=str(kwargs["workspace_dir"]),
            output_path="/tmp/successor-output.txt",
            agent_name="lane--0",
        )

    monkeypatch.setattr(
        followup_module,
        "spawn_turn_agent_session_successor",
        spawn_successor,
    )

    settle_gate_turn(record, gate_state="answered", reason="gate answered")

    assert len(spawned) == 1
    assert spawned[0]["agent_session"] == "lane"
    assert spawned[0]["suffix"] is None
    meta = json.loads((Path(artifacts_dir) / "agent_meta.json").read_text())
    assert meta["gate_followup_outcome"] == "launched"
    assert meta["gate_followup_agent"] == "lane--0"
    assert meta["gate_followup_agent"] != "lane--code"


def test_preparation_exception_persists_failure_without_placeholder_launch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_id = "prep-boom"
    gate = create_gate(gate_spec(request_id, turn=DEFAULT_TURN))
    artifacts_dir = make_gate_turn_member(
        request_id, gate.bundle_path, turn=DEFAULT_TURN
    )
    execute_gate_selection(gate.bundle_path, ["cleanup"], {}, source="test")
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None

    def exploding_launcher(*args: Any, **kwargs: Any) -> FollowupLaunchResult:
        del args, kwargs
        raise RuntimeError("model resolution failed")

    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.launch_gate_followup_agent", exploding_launcher
    )
    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.notify_handoff_failure",
        lambda *a, **k: None,
    )

    settle_gate_turn(record, gate_state="answered", reason="gate answered")

    meta = json.loads((Path(artifacts_dir) / "agent_meta.json").read_text())
    done = json.loads((Path(artifacts_dir) / "done.json").read_text())
    assert meta["gate_state"] == "answered"
    assert meta["gate_followup_outcome"] == "failed"
    assert "RuntimeError" in meta["gate_followup_error"]
    assert meta["gate_followup_error_stage"] == "launching"
    assert meta["gate_followup_error_type"] == "RuntimeError"
    assert done["gate_state"] == "answered"
    assert "gate_followup_agent" not in meta
