"""Gate row projection tests for TUI loaders."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.ace.tui.models._loaders._done_loaders import (
    _load_done_agent_for_dir,
    load_done_agents_from_snapshot,
)
from sase.ace.tui.models._loaders._meta_enrichment_filesystem import (
    enrich_agent_from_meta,
)
from sase.ace.tui.models._loaders._meta_enrichment_wire import (
    enrich_agent_from_meta_wire,
)
from sase.ace.tui.models.agent import Agent, AgentType
from sase.agent.status_buckets import HANDOFF_SETTLED_STATUSES, agent_status_bucket
from sase.ace.tui.models._loaders._meta_enrichment_gate import apply_gate_done
from sase.gate_turn.execution_failure import apply_member_failure_to_agent
from sase.core.agent_scan_wire import (
    AGENT_SCAN_WIRE_SCHEMA_VERSION,
    AgentArtifactRecordWire,
    AgentArtifactScanOptionsWire,
    AgentArtifactScanStatsWire,
    AgentArtifactScanWire,
    AgentMetaWire,
    DoneMarkerWire,
    AgentSessionTurnGateWire,
    AgentSessionTurnWire,
)


def _base_agent(*, status: str = "STARTING") -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name="gate-row",
        project_file="/tmp/gate.sase",
        status=status,
        start_time=datetime(2026, 8, 12, 9, 0, 0),
        raw_suffix="20260812090000",
    )


def test_settling_gate_meta_projects_start_label_and_bucket() -> None:
    agent = _base_agent()

    enrich_agent_from_meta_wire(
        agent,
        AgentMetaWire(
            name="alpha--gate",
            agent_session_turn=AgentSessionTurnWire(
                kind="gate",
                id="g123",
                state="settling",
                start_status="APPROVE",
                stop_status="APPROVED",
                label="Approve deploy",
                reason="Release needs confirmation",
                timeout_seconds=120.0,
                gate=AgentSessionTurnGateWire(kind="approval", accent="#0BCDEC"),
            ),
            run_started_at="2026-08-12T13:00:00Z",
            agent_session="alpha",
            agent_session_role="gate",
            role_suffix="--gate",
        ),
        waiting=None,
    )

    assert agent.is_gate is True
    assert agent.status == "APPROVE"
    assert agent.status_bucket == "Running"
    assert agent.gate_kind == "approval"
    assert agent.gate_label == "Approve deploy"
    assert agent.gate_reason == "Release needs confirmation"
    assert agent.gate_timeout_seconds == 120.0


def test_gate_starter_keeps_reference_without_gate_row_semantics() -> None:
    agent = _base_agent(status="DONE")

    enrich_agent_from_meta_wire(
        agent,
        AgentMetaWire(
            name="alpha--0",
            agent_session_turn=AgentSessionTurnWire(
                kind="gate",
                id="g123",
                state="pending",
                start_status="APPROVE",
                stop_status="APPROVED",
                gate=AgentSessionTurnGateWire(kind="approval"),
            ),
            agent_session="alpha",
            agent_session_role="root",
            role_suffix="--0",
            stopped_at="2026-08-12T13:03:00Z",
        ),
        waiting=None,
    )

    assert agent.gate_id == "g123"
    assert agent.is_gate is False
    assert agent.status == "DONE"
    assert agent.status_bucket != "Running"
    assert agent_status_bucket(agent) == "Done"


def test_filesystem_gate_meta_projects_detail_fields(tmp_path: Path) -> None:
    output = tmp_path / "gate.log"
    output.write_text("gate output\n", encoding="utf-8")
    (tmp_path / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": "alpha--gate",
                "gate_id": "g123",
                "gate_kind": "approval",
                "gate_state": "pending",
                "gate_start_status": "APPROVE",
                "gate_stop_status": "APPROVED",
                "gate_output_path": str(output),
                "gate_output_truncated": True,
                "gate_creator_agent": "alpha--0",
                "gate_next_action": "Continue after approval.",
                "gate_next_fork": "session",
                "gate_next_output": "results,tail",
                "gate_next_model": "gpt-5",
                "gate_elapsed_seconds": 12.5,
                "gate_workspace_policy": "inherit",
                "gate_bundle_path": str(tmp_path / "bundle"),
                "gate_notification_id": "n123",
                "gate_decision_path": str(tmp_path / "gate_decision.md"),
                "agent_session": "alpha",
                "agent_session_role": "gate",
                "role_suffix": "--gate",
            }
        ),
        encoding="utf-8",
    )
    agent = _base_agent()

    enrich_agent_from_meta(agent, str(tmp_path))

    assert agent.is_gate is True
    assert agent.status == "APPROVE"
    assert agent.status_bucket == "Stopped"
    assert agent.gate_output_path == str(output)
    assert agent.gate_output_truncated is True
    assert agent.gate_creator_agent == "alpha--0"
    assert agent.gate_next_action == "Continue after approval."
    assert agent.gate_next_output == "results,tail"
    assert agent.gate_elapsed_seconds == 12.5
    assert agent.gate_notification_id == "n123"
    assert agent.get_live_reply_content() == "gate output\n"


def test_filesystem_sudo_gate_meta_projects_live_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (tmp_path / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": "alpha--gate",
                "gate_id": "sudo-123",
                "gate_kind": "sudo",
                "gate_state": "pending",
                "gate_start_status": "SUDO",
                "gate_stop_status": "SUDOED",
                "gate_bundle_path": str(bundle),
                "agent_session": "alpha",
                "agent_session_role": "gate",
                "role_suffix": "--gate",
            }
        ),
        encoding="utf-8",
    )
    seen: list[Path] = []

    def fake_project_execution(path: Path) -> SimpleNamespace:
        seen.append(path)
        return SimpleNamespace(
            executing=True,
            finalize_proc_id="proc-detach-1",
        )

    monkeypatch.setattr(
        "sase.sudo.execution.project_execution",
        fake_project_execution,
    )
    agent = _base_agent()

    enrich_agent_from_meta(agent, str(tmp_path))

    assert seen == [bundle]
    assert agent.is_gate is True
    assert agent.gate_state == "pending"
    assert agent.status == "SUDO"
    assert agent.status_bucket == "Running"
    assert agent.gate_execution_active is True
    assert agent.gate_finalize_proc_id == "proc-detach-1"


def test_terminal_gate_done_projects_stop_label_and_followup_fields() -> None:
    snapshot = AgentArtifactScanWire(
        schema_version=AGENT_SCAN_WIRE_SCHEMA_VERSION,
        projects_root="/tmp/.sase/projects",
        options=AgentArtifactScanOptionsWire(),
        stats=AgentArtifactScanStatsWire(),
        records=[
            AgentArtifactRecordWire(
                project_name="sase",
                project_dir="/tmp/.sase/projects/sase",
                project_file="/tmp/.sase/projects/sase/sase.sase",
                workflow_dir_name="ace-run",
                artifact_dir="/tmp/.sase/projects/sase/artifacts/ace-run/20260812090000",
                timestamp="20260812090000",
                agent_meta=AgentMetaWire(
                    name="alpha--gate",
                    agent_session_turn=AgentSessionTurnWire(
                        kind="gate",
                        id="g123",
                        state="settling",
                        start_status="APPROVE",
                        stop_status="APPROVED",
                        gate=AgentSessionTurnGateWire(kind="approval"),
                    ),
                    run_started_at="2026-08-12T13:00:00Z",
                    stopped_at="2026-08-12T13:03:00Z",
                    agent_session="alpha",
                    agent_session_role="gate",
                    role_suffix="--gate",
                ),
                done=DoneMarkerWire(
                    outcome="gated",
                    cl_name="gate-row",
                    project_file="/tmp/.sase/projects/sase/sase.sase",
                    agent_session_turn=AgentSessionTurnWire(
                        kind="gate",
                        id="g123",
                        state="failed",
                        elapsed_seconds=180.0,
                        output_path="/tmp/gate.log",
                        output_truncated=True,
                        followup_outcome="not-launchable",
                        followup_error="no branch selected",
                        followup_degraded_reason="workspace unavailable",
                        followup_prompt_path="/tmp/followup.md",
                        gate=AgentSessionTurnGateWire(
                            kind="approval",
                            bundle_path="/tmp/gate-bundle",
                            notification_id="n123",
                        ),
                    ),
                    status_label="REVIEWED",
                ),
                has_done_marker=True,
            )
        ],
    )

    (agent,) = load_done_agents_from_snapshot(snapshot, {}, {})

    assert agent.is_gate is True
    assert agent.status == "REVIEWED"
    assert agent.status_bucket == "Failed"
    assert agent.gate_state == "failed"
    assert agent.gate_stop_status == "REVIEWED"
    assert agent.gate_elapsed_seconds == 180.0
    assert agent.gate_output_path == "/tmp/gate.log"
    assert agent.gate_output_truncated is True
    assert agent.gate_followup_error == "no branch selected"
    assert agent.gate_followup_prompt_path == "/tmp/followup.md"


def test_filesystem_done_gate_row_projects_custom_stop_status(tmp_path: Path) -> None:
    artifact_dir = tmp_path / "20260812090000"
    artifact_dir.mkdir()
    (artifact_dir / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": "alpha--gate",
                "gate_id": "g123",
                "gate_state": "settling",
                "gate_start_status": "APPROVE",
                "gate_stop_status": "APPROVED",
                "agent_session": "alpha",
                "agent_session_role": "gate",
                "role_suffix": "--gate",
            }
        ),
        encoding="utf-8",
    )
    (artifact_dir / "done.json").write_text(
        json.dumps(
            {
                "cl_name": "gate-row",
                "outcome": "gated",
                "project_file": "/tmp/gate.sase",
                "gate_id": "g123",
                "gate_state": "answered",
                "status_label": "APPROVED",
            }
        ),
        encoding="utf-8",
    )

    agent = _load_done_agent_for_dir(artifact_dir, "ace-run", {}, {})

    assert agent is not None
    assert agent.is_gate is True
    assert agent.status == "APPROVED"
    assert agent.gate_stop_status == "APPROVED"
    assert agent.gate_state == "answered"


def _enrich_gate_member(
    *,
    state: str,
    start_status: str,
    stop_status: str,
    kind: str | None = "approval",
) -> Agent:
    agent = _base_agent()
    enrich_agent_from_meta_wire(
        agent,
        AgentMetaWire(
            name="alpha--gate",
            agent_session_turn=AgentSessionTurnWire(
                kind="gate",
                id="g123",
                state=state,
                start_status=start_status,
                stop_status=stop_status,
                gate=AgentSessionTurnGateWire(kind=kind),
            ),
            agent_session="alpha",
            agent_session_role="gate",
            role_suffix="--gate",
        ),
        waiting=None,
    )
    return agent


def test_answered_handoff_gate_members_bucket_running() -> None:
    cases = (
        ("TALE", "TALE APPROVED", "approval"),
        ("PLAN", "PLAN APPROVED", "approval"),
        ("EPIC", "EPIC APPROVED", "approval"),
        ("QUESTION", "ANSWERED", "question"),
    )
    for start_status, stop_status, kind in cases:
        agent = _enrich_gate_member(
            state="answered",
            start_status=start_status,
            stop_status=stop_status,
            kind=kind,
        )
        assert agent.status == stop_status
        assert agent.status_bucket == "Running"
        assert agent_status_bucket(agent) == "Running"


def test_non_handoff_settled_gate_members_keep_gate_state_bucket() -> None:
    rejected = _enrich_gate_member(
        state="answered",
        start_status="PLAN",
        stop_status="PLAN REJECTED",
    )
    assert rejected.status == "PLAN REJECTED"
    assert rejected.status_bucket == "Done"
    assert agent_status_bucket(rejected) == "Done"

    cancelled = _enrich_gate_member(
        state="stopped",
        start_status="PLAN",
        stop_status="PLAN CANCELLED",
    )
    assert cancelled.status == "PLAN CANCELLED"
    assert cancelled.status_bucket == "Done"
    assert agent_status_bucket(cancelled) == "Done"

    timed_out = _enrich_gate_member(
        state="timeout",
        start_status="PLAN",
        stop_status="PLAN TIMED OUT",
    )
    assert timed_out.status == "PLAN TIMED OUT"
    assert timed_out.status_bucket == "Failed"
    assert agent_status_bucket(timed_out) == "Failed"

    failed = _enrich_gate_member(
        state="failed",
        start_status="PLAN",
        stop_status="PLAN FAILED",
    )
    assert failed.status == "PLAN FAILED"
    assert failed.status_bucket == "Failed"
    assert agent_status_bucket(failed) == "Failed"

    pending = _enrich_gate_member(
        state="pending",
        start_status="TALE",
        stop_status="TALE APPROVED",
    )
    assert pending.status == "TALE"
    assert pending.status_bucket == "Stopped"
    assert agent_status_bucket(pending) == "Stopped"


def test_done_marker_answered_tale_approved_buckets_running() -> None:
    snapshot = AgentArtifactScanWire(
        schema_version=AGENT_SCAN_WIRE_SCHEMA_VERSION,
        projects_root="/tmp/.sase/projects",
        options=AgentArtifactScanOptionsWire(),
        stats=AgentArtifactScanStatsWire(),
        records=[
            AgentArtifactRecordWire(
                project_name="sase",
                project_dir="/tmp/.sase/projects/sase",
                project_file="/tmp/.sase/projects/sase/sase.sase",
                workflow_dir_name="ace-run",
                artifact_dir="/tmp/.sase/projects/sase/artifacts/ace-run/20260812090000",
                timestamp="20260812090000",
                agent_meta=AgentMetaWire(
                    name="alpha--gate",
                    agent_session_turn=AgentSessionTurnWire(
                        kind="gate",
                        id="g123",
                        state="settling",
                        start_status="TALE",
                        stop_status="TALE APPROVED",
                        gate=AgentSessionTurnGateWire(kind="approval"),
                    ),
                    run_started_at="2026-08-12T13:00:00Z",
                    stopped_at="2026-08-12T13:03:00Z",
                    agent_session="alpha",
                    agent_session_role="gate",
                    role_suffix="--gate",
                ),
                done=DoneMarkerWire(
                    outcome="gated",
                    cl_name="gate-row",
                    project_file="/tmp/.sase/projects/sase/sase.sase",
                    agent_session_turn=AgentSessionTurnWire(
                        kind="gate",
                        id="g123",
                        state="answered",
                        gate=AgentSessionTurnGateWire(kind="approval"),
                    ),
                    status_label="TALE APPROVED",
                ),
                has_done_marker=True,
            )
        ],
    )

    (agent,) = load_done_agents_from_snapshot(snapshot, {}, {})

    assert agent.is_gate is True
    assert agent.status == "TALE APPROVED"
    assert agent.gate_state == "answered"
    assert agent.status_bucket == "Running"
    assert agent_status_bucket(agent) == "Running"


def test_filesystem_done_gate_row_tale_approved_buckets_running(
    tmp_path: Path,
) -> None:
    artifact_dir = tmp_path / "20260812090000"
    artifact_dir.mkdir()
    (artifact_dir / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": "alpha--gate",
                "gate_id": "g123",
                "gate_state": "settling",
                "gate_start_status": "TALE",
                "gate_stop_status": "TALE APPROVED",
                "agent_session": "alpha",
                "agent_session_role": "gate",
                "role_suffix": "--gate",
            }
        ),
        encoding="utf-8",
    )
    (artifact_dir / "done.json").write_text(
        json.dumps(
            {
                "cl_name": "gate-row",
                "outcome": "gated",
                "project_file": "/tmp/gate.sase",
                "gate_id": "g123",
                "gate_state": "answered",
                "status_label": "TALE APPROVED",
            }
        ),
        encoding="utf-8",
    )

    agent = _load_done_agent_for_dir(artifact_dir, "ace-run", {}, {})

    assert agent is not None
    assert agent.is_gate is True
    assert agent.status == "TALE APPROVED"
    assert agent.gate_state == "answered"
    assert agent.status_bucket == "Running"
    assert agent_status_bucket(agent) == "Running"


_COLLIDING_LABELS = (*sorted(HANDOFF_SETTLED_STATUSES), "PLAN FAILED")


def _settle_through_done(agent: Agent, *, kind: str | None, label: str) -> None:
    apply_gate_done(
        agent,
        gate_id="g123",
        gate_kind=kind,
        gate_state="answered",
        status_label=label,
    )


@pytest.mark.parametrize("label", _COLLIDING_LABELS)
def test_answered_custom_gate_label_never_picks_its_bucket(label: str) -> None:
    from_meta = _enrich_gate_member(
        state="answered", start_status="REPAIR?", stop_status=label, kind="custom"
    )
    from_done = _enrich_gate_member(
        state="settling", start_status="REPAIR?", stop_status=label, kind="custom"
    )
    assert from_done.status_bucket == "Running"
    _settle_through_done(from_done, kind="custom", label=label)

    for agent in (from_meta, from_done):
        assert agent.status == label
        assert agent_status_bucket(agent) == "Done"


@pytest.mark.parametrize("label", _COLLIDING_LABELS)
def test_unsettled_custom_gate_with_colliding_start_label_uses_its_state(
    label: str,
) -> None:
    def gate(state: str) -> Agent:
        return _enrich_gate_member(
            state=state, start_status=label, stop_status="REPAIRED", kind="custom"
        )

    pending, settling, failed = gate("pending"), gate("settling"), gate("settling")
    apply_member_failure_to_agent(failed, {"stage": "command", "code": "boom"})

    assert pending.status == settling.status == label
    assert agent_status_bucket(pending) == "Stopped"
    assert agent_status_bucket(settling) == "Running"
    # A recoverable failure waits for a human instead of looking busy.
    assert agent_status_bucket(failed) == "Stopped"


@pytest.mark.parametrize("kind", ["approval", "plan", "epic_plan", "question", None])
def test_built_in_and_unknown_gate_kinds_keep_label_buckets(kind: str | None) -> None:
    for label in _COLLIDING_LABELS:
        expected = "Failed" if label == "PLAN FAILED" else "Running"
        from_meta = _enrich_gate_member(
            state="answered", start_status="PLAN", stop_status=label, kind=kind
        )
        from_done = _enrich_gate_member(
            state="settling", start_status="PLAN", stop_status=label, kind=kind
        )
        _settle_through_done(from_done, kind=kind, label=label)
        for agent in (from_meta, from_done):
            assert agent.status == label
            assert agent_status_bucket(agent) == expected, label
