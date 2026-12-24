"""Real compiled-binding coverage for monitor and follow-up host-completion shapes."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from sase.agent import host_completion
from tests._host_completion_real import (
    assert_pending_cleared,
    bind_named_session,
    gate_meta,
    gated_done,
    monitor_meta,
    monitored_done,
    reset_index,
    root_turn,
    write_project,
    write_turn,
)


def test_lookup_real_epic_monitor_created_and_failed(
    monkeypatch, tmp_path: Path
) -> None:
    projects_dir = tmp_path / "projects"
    root_dir = root_turn(projects_dir)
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
    root_dir = root_turn(projects_dir)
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


def test_lookup_real_monitor_owner_liveness_without_running_marker(
    monkeypatch, tmp_path: Path
) -> None:
    projects_dir = tmp_path / "projects"
    root_dir = root_turn(projects_dir)
    bind_named_session(monkeypatch, tmp_path, projects_dir, root_dir)

    # Pre-PID monitor startup stays waiting without running.json or supervisor fields.
    write_turn(
        projects_dir,
        timestamp="20261219104000",
        name="worker--mon-pre",
        agent_session="worker",
        parent_timestamp=root_dir.name,
        extra_meta=monitor_meta(state="running", monitor_id="mon-pre-pid"),
    )
    write_project(projects_dir)
    pre_pid = host_completion.lookup("worker")
    assert pre_pid is not None
    assert pre_pid.verdict == "unknown"
    assert pre_pid.waiting is True
    assert_pending_cleared(pre_pid)

    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    mon_ts = "20261219104100"
    try:
        mon_dir = write_turn(
            projects_dir,
            timestamp=mon_ts,
            name="worker--mon-live",
            pid=proc.pid,
            agent_session="worker",
            parent_timestamp=root_dir.name,
            extra_meta=monitor_meta(state="running", monitor_id="mon-live"),
        )
        assert not (mon_dir / "running.json").exists()

        # Verified live owner claim without supervisor fields is running.
        write_project(projects_dir, [(7, proc.pid, mon_ts)])
        reset_index(tmp_path)
        live = host_completion.lookup("worker")
        assert live is not None
        assert live.verdict == "running"
        assert live.waiting is False
        assert_pending_cleared(live)

        # Wrong project claim PID fails closed to unknown without waiting.
        write_project(projects_dir, [(7, proc.pid + 1, mon_ts)])
        wrong_claim = host_completion.lookup("worker")
        assert wrong_claim is not None
        assert wrong_claim.verdict == "unknown"
        assert wrong_claim.waiting is False
        assert_pending_cleared(wrong_claim)

        # Restore matching claim before killing the process so dead-owner test hits PID probe.
        write_project(projects_dir, [(7, proc.pid, mon_ts)])
    finally:
        proc.terminate()
        proc.wait(timeout=5)

    dead = host_completion.lookup("worker")
    assert dead is not None
    assert dead.verdict == "unknown"
    assert dead.waiting is False
    assert_pending_cleared(dead)
