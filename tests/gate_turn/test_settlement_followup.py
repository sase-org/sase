"""Settlement ordering, launch wiring, and ``creator_live`` suppression."""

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
from sase.gate_turn.claims import GATE_WORKSPACE_CLAIM_WORKFLOW
from sase.gate_turn.settlement import settle_gate_turn
from sase.gate_turn.store import read_gate_turn_marker
from sase.notification_gates.executor import execute_gate_selection
from sase.notification_gates.service import create_gate
from sase.plan_chain import PLAN_CHAIN_CODER_SUFFIX
from sase.plan_gate import build_plan_approval_gate_spec
from sase.plan_gate_turn.create import plan_gate_turn_block
from sase.running_field import WorkspaceClaim, get_claimed_workspaces
from sase.turns.followup import FollowupLaunchResult
from tests._plan_gate_fixtures import write_plan
from tests.gate_turn._settlement_followup_helpers import (
    DEFAULT_TURN,
    FAILED_BRANCH_TURN,
    gate_spec,
    make_gate_turn_member,
    sandbox_home,
)
from tests.monitor._fixtures import record_from_disk
from tests.plan_validation_helpers import VALID_TALE_PLAN

__all__ = ["sandbox_home"]


def _write_response(
    bundle_path: Path,
    selected_option_ids: tuple[str, ...],
    *,
    result: dict[str, Any] | None = None,
) -> None:
    response = {
        "selected_option_ids": list(selected_option_ids),
        "source": "test",
        "responded_at_unix": 1_787_000_000.0,
        "result": result or {},
        "option_results": [],
    }
    (bundle_path / "response.json").write_text(
        json.dumps(response, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _fake_launcher(
    artifacts_dir: str, meta: dict[str, Any], **kwargs: Any
) -> FollowupLaunchResult:
    """Mimic a real launcher's side effect of persisting the agent field.

    ``settle_turn_claim_and_followup`` only records the launch *outcome*
    itself -- persisting the agent name is the launcher's own job (done via
    ``record_followup_launched``), so a fake standing in for a real launcher
    must do it too, or ``gate_followup_agent`` never reaches ``meta``/disk.
    """
    del kwargs
    from sase.axe.run_agent_helpers_artifacts import update_meta_field

    meta["gate_followup_agent"] = "lane--1"
    update_meta_field(artifacts_dir, "gate_followup_agent", "lane--1")
    return FollowupLaunchResult(launched=True, agent_name="lane--1")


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
        return _fake_launcher(called_artifacts_dir, meta)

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
    _write_response(gate.bundle_path, ("cleanup",), result={"status": "ok"})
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
    _write_response(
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
        return _fake_launcher(called_artifacts_dir, meta, **kwargs)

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
        return _fake_launcher(*args)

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
        return _fake_launcher(*args)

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
        return _fake_launcher(*args)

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
        "sase.gate_turn.handoff_launch.launch_gate_followup_agent", _fake_launcher
    )

    settle_gate_turn(record, gate_state="answered", reason="gate answered")

    done = json.loads((Path(artifacts_dir) / "done.json").read_text())
    assert done["gate_followup_outcome"] == "launched"
    assert done["gate_followup_agent"] == "lane--1"
