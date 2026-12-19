"""Real compiled-binding coverage for gate and monitor host-completion shapes."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from sase.agent import host_completion
from tests._host_completion_real import (
    assert_pending_cleared,
    bind_named_session,
    gate_meta,
    gated_done,
    monitor_meta,
    monitored_done,
    reset_index,
    write_project,
    write_turn,
)


def _root_turn(projects_dir: Path, timestamp: str = "20261219100000") -> Path:
    return write_turn(
        projects_dir,
        timestamp=timestamp,
        name="worker",
        done={"outcome": "completed", "model": "gpt-test"},
    )


@pytest.mark.parametrize(
    ("kind", "gate_id", "notification_id"),
    [
        ("plan", "plan-gate", "plan-notif"),
        ("epic_plan", "epic-gate", "epic-notif"),
    ],
)
def test_lookup_real_pending_plan_and_epic_gates_report_kind(
    monkeypatch, tmp_path: Path, kind: str, gate_id: str, notification_id: str
) -> None:
    projects_dir = tmp_path / "projects"
    root_dir = _root_turn(projects_dir)
    write_turn(
        projects_dir,
        timestamp="20261219100100",
        name="worker--gate",
        agent_session="worker",
        parent_timestamp=root_dir.name,
        extra_meta=gate_meta(
            kind=kind,
            state="pending",
            gate_id=gate_id,
            notification_id=notification_id,
        ),
    )
    write_project(projects_dir)
    bind_named_session(monkeypatch, tmp_path, projects_dir, root_dir)

    result = host_completion.lookup("worker")
    assert result is not None
    assert result.verdict == "needs_you"
    assert result.waiting is False
    assert result.pending_gate_id == gate_id
    assert result.pending_notification_id == notification_id
    assert result.pending_gate_kind == kind


def test_lookup_real_gate_directory_settles_from_pending_to_waiting(
    monkeypatch, tmp_path: Path
) -> None:
    projects_dir = tmp_path / "projects"
    root_dir = _root_turn(projects_dir)
    gate_dir = write_turn(
        projects_dir,
        timestamp="20261219100110",
        name="worker--gate",
        agent_session="worker",
        parent_timestamp=root_dir.name,
        extra_meta=gate_meta(
            kind="plan",
            state="pending",
            gate_id="tale-gate",
            notification_id="tale-notif",
            stop_status="TALE APPROVED",
        ),
    )
    write_project(projects_dir)
    bind_named_session(monkeypatch, tmp_path, projects_dir, root_dir)

    pending = host_completion.lookup("worker")
    assert pending is not None
    assert pending.verdict == "needs_you"
    assert pending.pending_gate_kind == "plan"
    assert pending.pending_gate_id == "tale-gate"
    assert pending.pending_notification_id == "tale-notif"

    settled = gate_meta(
        kind="plan",
        state="answered",
        gate_id="tale-gate",
        notification_id="tale-notif",
        stop_status="TALE APPROVED",
        selected=["approve", "commit"],
    )
    (gate_dir / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": "worker--gate",
                "workspace_num": 7,
                "agent_session": "worker",
                "parent_timestamp": root_dir.name,
                **settled,
            }
        ),
        encoding="utf-8",
    )
    (gate_dir / "done.json").write_text(
        json.dumps(gated_done({**settled, "name": "worker--gate"})),
        encoding="utf-8",
    )
    reset_index(tmp_path)

    waiting = host_completion.lookup("worker")
    assert waiting is not None
    assert waiting.verdict == "unknown"
    assert waiting.waiting is True
    assert waiting.outcome == "gated"
    assert_pending_cleared(waiting)


def test_lookup_real_queued_child_wins_then_question_needs_you(
    monkeypatch, tmp_path: Path
) -> None:
    projects_dir = tmp_path / "projects"
    root_dir = _root_turn(projects_dir)
    write_turn(
        projects_dir,
        timestamp="20261219100300",
        name="queued-coder",
        agent_session="worker",
        parent_timestamp=root_dir.name,
        waiting={"slot_requested_at": "2026-12-19T10:03:00Z"},
    )
    write_project(projects_dir)
    bind_named_session(monkeypatch, tmp_path, projects_dir, root_dir)

    queued = host_completion.lookup("worker")
    assert queued is not None
    assert queued.verdict == "unknown"
    assert queued.waiting is True
    assert_pending_cleared(queued)

    write_turn(
        projects_dir,
        timestamp="20261219100400",
        name="worker--gate",
        agent_session="worker",
        parent_timestamp=root_dir.name,
        extra_meta=gate_meta(
            kind="question",
            state="pending",
            gate_id="question-gate",
            notification_id="question-notif",
        ),
    )
    reset_index(tmp_path)

    question = host_completion.lookup("worker")
    assert question is not None
    assert question.verdict == "needs_you"
    assert question.pending_gate_id == "question-gate"
    assert question.pending_notification_id == "question-notif"
    assert question.pending_gate_kind == "question"


def test_lookup_real_answered_tale_then_live_coder_is_running(
    monkeypatch, tmp_path: Path
) -> None:
    projects_dir = tmp_path / "projects"
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        root_dir = _root_turn(projects_dir)
        answered = gate_meta(
            kind="plan",
            state="answered",
            gate_id="live-gate",
            notification_id="live-notif",
            stop_status="TALE APPROVED",
            selected=["approve"],
        )
        write_turn(
            projects_dir,
            timestamp="20261219100500",
            name="worker--gate",
            agent_session="worker",
            parent_timestamp=root_dir.name,
            extra_meta=answered,
            done=gated_done({**answered, "name": "worker--gate"}),
        )
        coder_ts = "20261219100600"
        coder_dir = write_turn(
            projects_dir,
            timestamp=coder_ts,
            name="worker--code",
            pid=proc.pid,
            agent_session="worker",
            parent_timestamp=root_dir.name,
        )
        write_project(projects_dir, [(7, proc.pid, coder_ts)])
        bind_named_session(monkeypatch, tmp_path, projects_dir, root_dir)

        assert not (coder_dir / "running.json").exists()
        live = host_completion.lookup("worker")
        assert live is not None
        assert live.verdict == "running"
        assert live.latest_turn == "worker--code"
        assert_pending_cleared(live)
    finally:
        proc.terminate()
        proc.wait(timeout=5)


@pytest.mark.parametrize(
    ("state", "stop_status", "selected", "verdict", "waiting", "outcome"),
    [
        (
            "answered",
            "PLAN REJECTED",
            ["reject"],
            "failed",
            False,
            "plan_rejected",
        ),
        (
            "answered",
            "PLAN COMMITTED",
            ["commit"],
            "unknown",
            False,
            "plan_committed",
        ),
        ("stopped", None, None, "failed", False, "cancelled"),
        ("timeout", None, None, "failed", False, "timeout"),
        ("failed", None, None, "failed", False, "failed"),
    ],
)
def test_lookup_real_terminal_plan_gate_outcomes(
    monkeypatch,
    tmp_path: Path,
    state: str,
    stop_status: str | None,
    selected: list[str] | None,
    verdict: str,
    waiting: bool,
    outcome: str,
) -> None:
    projects_dir = tmp_path / "projects"
    root_dir = _root_turn(projects_dir)
    meta = gate_meta(
        kind="plan",
        state=state,
        gate_id=f"{state}-gate",
        notification_id=f"{state}-notif",
        stop_status=stop_status,
        selected=selected,
    )
    write_turn(
        projects_dir,
        timestamp="20261219100700",
        name="worker--gate",
        agent_session="worker",
        parent_timestamp=root_dir.name,
        extra_meta=meta,
        done=gated_done({**meta, "name": "worker--gate"}),
    )
    write_project(projects_dir)
    bind_named_session(monkeypatch, tmp_path, projects_dir, root_dir)

    result = host_completion.lookup("worker")
    assert result is not None
    assert result.verdict == verdict
    assert result.waiting is waiting
    assert result.outcome == outcome
    assert_pending_cleared(result)


def test_lookup_real_epic_monitor_created_and_failed(
    monkeypatch, tmp_path: Path
) -> None:
    projects_dir = tmp_path / "projects"
    root_dir = _root_turn(projects_dir)
    approved = gate_meta(
        kind="epic_plan",
        state="answered",
        gate_id="epic-ok",
        notification_id="epic-ok-notif",
        stop_status="EPIC APPROVED",
        selected=["approve"],
    )
    write_turn(
        projects_dir,
        timestamp="20261219100800",
        name="worker--gate",
        agent_session="worker",
        parent_timestamp=root_dir.name,
        extra_meta=approved,
        done=gated_done({**approved, "name": "worker--gate"}),
    )
    created = monitor_meta(
        state="completed",
        monitor_id="mon-created",
        stop_status="EPIC CREATED",
        supervisor=True,
    )
    write_turn(
        projects_dir,
        timestamp="20261219100900",
        name="worker--mon",
        agent_session="worker",
        parent_timestamp=root_dir.name,
        extra_meta=created,
        done=monitored_done({**created, "name": "worker--mon"}),
    )
    write_project(projects_dir)
    bind_named_session(monkeypatch, tmp_path, projects_dir, root_dir)

    waiting = host_completion.lookup("worker")
    assert waiting is not None
    assert waiting.verdict == "unknown"
    assert waiting.waiting is True
    assert waiting.outcome == "monitored"
    assert_pending_cleared(waiting)

    failed = monitor_meta(
        state="failed",
        monitor_id="mon-failed",
        stop_status="EPIC CREATED",
        supervisor=True,
    )
    write_turn(
        projects_dir,
        timestamp="20261219101000",
        name="worker--mon-0",
        agent_session="worker",
        parent_timestamp=root_dir.name,
        extra_meta=failed,
        done=monitored_done({**failed, "name": "worker--mon-0"}),
    )
    reset_index(tmp_path)

    crashed = host_completion.lookup("worker")
    assert crashed is not None
    assert crashed.verdict == "failed"
    assert crashed.outcome == "failed"
    assert_pending_cleared(crashed)


def test_lookup_real_followups_monitor_startup_and_prepared(
    monkeypatch, tmp_path: Path
) -> None:
    projects_dir = tmp_path / "projects"
    root_dir = _root_turn(projects_dir)
    failed_handoff = gate_meta(
        kind="plan",
        state="answered",
        gate_id="handoff-fail",
        notification_id="handoff-fail-notif",
        stop_status="TALE APPROVED",
        selected=["approve"],
        followup_outcome="not-launchable",
    )
    write_turn(
        projects_dir,
        timestamp="20261219101100",
        name="worker--gate",
        agent_session="worker",
        parent_timestamp=root_dir.name,
        extra_meta=failed_handoff,
        done=gated_done({**failed_handoff, "name": "worker--gate"}),
    )
    write_project(projects_dir)
    bind_named_session(monkeypatch, tmp_path, projects_dir, root_dir)

    failed = host_completion.lookup("worker")
    assert failed is not None
    assert failed.verdict == "failed"
    assert failed.outcome == "followup_failed"
    assert_pending_cleared(failed)

    suppressed = gate_meta(
        kind="plan",
        state="answered",
        gate_id="handoff-suppressed",
        notification_id="handoff-suppressed-notif",
        stop_status="TALE APPROVED",
        selected=["approve", "commit"],
        followup_outcome="suppressed",
    )
    write_turn(
        projects_dir,
        timestamp="20261219101200",
        name="worker--gate-0",
        agent_session="worker",
        parent_timestamp=root_dir.name,
        extra_meta=suppressed,
        done=gated_done({**suppressed, "name": "worker--gate-0"}),
    )
    reset_index(tmp_path)
    quiet = host_completion.lookup("worker")
    assert quiet is not None
    assert quiet.verdict == "unknown"
    assert quiet.waiting is False
    assert quiet.outcome == "gate_answered"
    assert_pending_cleared(quiet)

    write_turn(
        projects_dir,
        timestamp="20261219101300",
        name="worker--mon",
        agent_session="worker",
        parent_timestamp=root_dir.name,
        extra_meta=monitor_meta(state="running", monitor_id="mon-start"),
    )
    reset_index(tmp_path)
    startup = host_completion.lookup("worker")
    assert startup is not None
    assert startup.verdict == "unknown"
    assert startup.waiting is True
    assert_pending_cleared(startup)

    prepared = monitor_meta(
        state="completed",
        monitor_id="mon-prepared",
        stop_status="EPIC CREATED",
        supervisor=True,
        completion_ref="intent:prepared",
    )
    write_turn(
        projects_dir,
        timestamp="20261219101400",
        name="worker--mon-0",
        agent_session="worker",
        parent_timestamp=root_dir.name,
        extra_meta=prepared,
        done=monitored_done({**prepared, "name": "worker--mon-0"}),
    )
    reset_index(tmp_path)
    prepared_result = host_completion.lookup("worker")
    assert prepared_result is not None
    assert prepared_result.verdict == "unknown"
    assert prepared_result.waiting is False
    assert_pending_cleared(prepared_result)
