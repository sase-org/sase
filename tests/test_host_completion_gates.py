"""Real compiled-binding coverage for gate host-completion states."""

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
    reset_index,
    root_turn,
    write_project,
    write_turn,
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
    root_dir = root_turn(projects_dir)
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
    root_dir = root_turn(projects_dir)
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
    root_dir = root_turn(projects_dir)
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
        root_dir = root_turn(projects_dir)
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
    root_dir = root_turn(projects_dir)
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
