"""Tests for dead-supervisor reconciliation outcomes."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from sase.bead.epic_launch_handoff import (
    CompletionNotificationPayload,
    defer_epic_completion_until_monitor_settlement,
)
from sase.monitor.models import MonitorRecord
from sase.monitor.output import OutputCapture
from sase.monitor.start import MONITOR_WORKSPACE_CLAIM_WORKFLOW
from sase.monitor.store import list_monitors, reconcile_dead_supervisors, stop_monitor
from sase.notifications.store import load_notifications
from sase.running_field import WorkspaceClaim, get_claimed_workspaces

from ._fixtures import (
    DEAD_PID,
    make_starter_agent,
    patch_project_records,
    record_from_disk,
    write_project_file,
)


@pytest.fixture(autouse=True)
def _sandbox_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))


def test_dead_supervisor_reconciliation_kills_tree_releases_claim_and_settles(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sase.monitor.reconcile as reconcile_module

    child = subprocess.Popen(
        ["sh", "-c", "trap '' TERM; sleep 30 & wait"],
        start_new_session=True,
    )
    workspace = tmp_path / "plain"
    workspace.mkdir()
    project_file = write_project_file(
        "proj",
        running_claims=[
            WorkspaceClaim(
                workspace_num=0,
                workflow=MONITOR_WORKSPACE_CLAIM_WORKFLOW,
                cl_name="acme",
                pid=DEAD_PID,
                artifacts_timestamp="20260812120000",
            )
        ],
    )
    monitor_dir = make_starter_agent(
        "proj",
        "20260812120000",
        "acme--mon",
        agent_session="acme",
        agent_session_role="monitor",
        monitor_id="aaa",
        monitor_state="running",
        monitor_command="sleep 60",
        monitor_stop_status="MONITORED",
        monitor_pgid=child.pid,
        pid=DEAD_PID,
        workspace_num=0,
        workspace_dir=str(workspace),
        cl_name="acme",
    )
    (Path(monitor_dir) / "live_reply.md").write_text("before crash\n")
    patch_project_records(monkeypatch, [monitor_dir])
    monkeypatch.setattr(reconcile_module, "_RECONCILE_KILL_GRACE_SECONDS", 0.05)

    try:
        record = MonitorRecord.from_record(record_from_disk(monitor_dir))

        result = stop_monitor(record)

        assert result.monitor_state == "failed"
        assert result.settled is True
        assert get_claimed_workspaces(project_file) == []
        on_disk_meta = json.loads((Path(monitor_dir) / "agent_meta.json").read_text())
        assert on_disk_meta["monitor_settled"] is True
        on_disk_done = json.loads((Path(monitor_dir) / "done.json").read_text())
        assert on_disk_done["monitor_state"] == "failed"
        assert isinstance(on_disk_done["finished_at"], int | float)
        assert on_disk_done["error"].startswith(
            "monitor supervisor died without reporting"
        )
        log_text = (Path(monitor_dir) / "live_reply.md").read_text()
        assert "before crash" in log_text
        assert "monitor supervisor died without reporting" in log_text
        # Dead-supervisor reconciliation is notification-neutral: the
        # failure is discoverable via done.json/agent_meta.json above only.
        assert load_notifications() == []
        child.wait(timeout=5)
        _wait_for_process_group_gone(child.pid)
    finally:
        if child.poll() is None:
            _kill_process_group(child.pid)
            child.wait(timeout=5)


def test_dead_supervisor_reconciliation_publishes_deferred_epic_completion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root_dir = make_starter_agent(
        "proj",
        "20260812115900",
        "acme",
        agent_session="acme",
        agent_session_role="root",
        cl_name="acme",
    )
    monitor_dir = make_starter_agent(
        "proj",
        "20260812120000",
        "acme--mon",
        agent_session="acme",
        agent_session_role="monitor",
        monitor_id="aaa",
        monitor_state="running",
        monitor_command="sleep 60",
        monitor_stop_status="EPIC CREATED",
        monitor_pgid=DEAD_PID,
        pid=DEAD_PID,
        workspace_num=0,
        workspace_dir="/work",
        cl_name="acme",
    )
    patch_project_records(monkeypatch, [root_dir, monitor_dir])
    payload = CompletionNotificationPayload(
        sender="user-agent",
        cl_name="acme",
        success=True,
        notes=["planner completed"],
        action="JumpToAgent",
        action_data={
            "cl_name": "acme",
            "raw_suffix": Path(root_dir).name,
        },
        extra_files=["/tmp/report.md"],
        silent=False,
        tags=["done"],
    )
    assert defer_epic_completion_until_monitor_settlement(
        root_dir,
        monitor_dir,
        payload,
    )

    record = MonitorRecord.from_record(record_from_disk(monitor_dir))
    result = stop_monitor(record)

    assert result.monitor_state == "failed"
    notifications = load_notifications()
    assert len(notifications) == 1
    notification = notifications[0]
    assert notification.sender == "user-agent"
    assert notification.notes == ["planner completed"]
    assert notification.files == ["/tmp/report.md"]
    assert notification.action == "JumpToAgent"
    assert notification.tags == ["done"]
    assert notification.action_data["cl_name"] == "acme"
    assert notification.action_data["raw_suffix"] == Path(monitor_dir).name
    assert notification.action_data["agent_session_root_suffix"] == Path(root_dir).name
    assert notification.action_data["agent_root_timestamp"] == Path(root_dir).name

    assert reconcile_dead_supervisors(project="proj") == []
    assert [row.id for row in load_notifications()] == [notification.id]


def test_dead_supervisor_reconciliation_launches_recorded_followup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sase.monitor._settlement_followup as settlement_module

    monitor_dir = make_starter_agent(
        "proj",
        "20260812120000",
        "acme--mon",
        agent_session="acme",
        agent_session_role="monitor",
        monitor_id="aaa",
        monitor_state="running",
        monitor_command="just check-full",
        monitor_stop_status="MONITORED",
        monitor_next_action="fix the failure",
        monitor_pgid=DEAD_PID,
        pid=DEAD_PID,
        workspace_num=0,
        workspace_dir="/work",
        cl_name="acme",
    )
    patch_project_records(monkeypatch, [monitor_dir])
    calls: list[dict[str, object]] = []

    def fake_launch_followup_agent(
        artifacts_dir: str,
        meta: dict[str, object],
        **kwargs: object,
    ) -> bool:
        capture = kwargs["capture"]
        assert isinstance(capture, OutputCapture)
        calls.append(
            {
                "artifacts_dir": artifacts_dir,
                "monitor_state": kwargs["monitor_state"],
                "output": capture.retained_text(),
                "transfer_from_pid": kwargs["transfer_from_pid"],
            }
        )
        meta["monitor_followup_agent"] = "acme--next"
        return True

    monkeypatch.setattr(
        settlement_module, "launch_followup_agent", fake_launch_followup_agent
    )

    record = MonitorRecord.from_record(record_from_disk(monitor_dir))
    result = stop_monitor(record)

    assert result.monitor_state == "failed"
    assert result.followup_agent == "acme--next"
    assert calls == [
        {
            "artifacts_dir": monitor_dir,
            "monitor_state": "failed",
            "output": "monitor supervisor died without reporting\n",
            "transfer_from_pid": DEAD_PID,
        }
    ]


def test_dead_supervisor_reconciliation_records_project_file_and_finalizes_workflow_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_file = write_project_file(
        "proj",
        running_claims=[
            WorkspaceClaim(
                workspace_num=0,
                workflow=MONITOR_WORKSPACE_CLAIM_WORKFLOW,
                cl_name="acme",
                pid=DEAD_PID,
                artifacts_timestamp="20260812120000",
            )
        ],
    )
    monitor_dir = make_starter_agent(
        "proj",
        "20260812120000",
        "acme--mon",
        agent_session="acme",
        agent_session_role="monitor",
        monitor_id="aaa",
        monitor_state="running",
        monitor_command="sleep 60",
        monitor_stop_status="MONITORED",
        monitor_pgid=DEAD_PID,
        pid=DEAD_PID,
        workspace_num=0,
        workspace_dir="/work",
        cl_name="acme",
    )
    workflow_state_path = Path(monitor_dir) / "workflow_state.json"
    workflow_state_path.write_text(
        json.dumps(
            {
                "workflow_name": "run",
                "status": "running",
                "current_step_index": 0,
                "steps": [],
                "context": {"cl_name": "acme"},
                "artifacts_dir": monitor_dir,
                "pid": os.getpid(),
                "appears_as_agent": True,
            }
        ),
        encoding="utf-8",
    )
    patch_project_records(monkeypatch, [monitor_dir])

    record = MonitorRecord.from_record(record_from_disk(monitor_dir))
    result = stop_monitor(record)

    assert result.monitor_state == "failed"
    on_disk_done = json.loads((Path(monitor_dir) / "done.json").read_text())
    assert on_disk_done["project_file"] == project_file

    workflow_state = json.loads(workflow_state_path.read_text())
    assert workflow_state["status"] == "completed"
    assert workflow_state["appears_as_agent"] is True
    assert workflow_state["context"] == {"cl_name": "acme"}


def test_pre_reboot_monitor_reconciles_to_lost_with_one_notice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sase.monitor.reconcile as reconcile_module
    from sase.monitor.settlement import LOST_FOLLOWUP_ERROR

    workspace = tmp_path / "plain"
    workspace.mkdir()
    project_file = write_project_file(
        "proj",
        running_claims=[
            WorkspaceClaim(
                workspace_num=0,
                workflow=MONITOR_WORKSPACE_CLAIM_WORKFLOW,
                cl_name="acme",
                pid=DEAD_PID,
                artifacts_timestamp="20260812120000",
            )
        ],
    )
    monitor_dir = make_starter_agent(
        "proj",
        "20260812120000",
        "acme--mon",
        agent_session="acme",
        agent_session_role="monitor",
        monitor_id="aaa",
        monitor_state="running",
        monitor_command="just check-full",
        monitor_stop_status="MONITORED",
        monitor_next_action="fix the failure",
        monitor_supervisor_identity="old-boot:123",
        monitor_pgid=12345,
        pid=DEAD_PID,
        workspace_num=0,
        workspace_dir=str(workspace),
        cl_name="acme",
    )
    patch_project_records(monkeypatch, [monitor_dir])
    signaled: list[tuple[int, int]] = []
    monkeypatch.setattr(reconcile_module, "_current_boot_id", lambda: "new-boot")
    monkeypatch.setattr(
        os,
        "killpg",
        lambda pgid, sig: signaled.append((pgid, sig)),
    )

    record = MonitorRecord.from_record(record_from_disk(monitor_dir))
    result = stop_monitor(record)

    assert result.monitor_state == "lost"
    assert result.status_bucket == "Failed"
    assert signaled == []
    done = json.loads((Path(monitor_dir) / "done.json").read_text())
    assert done["monitor_state"] == "lost"
    assert done["monitor_followup_error"] == LOST_FOLLOWUP_ERROR
    assert get_claimed_workspaces(project_file) == []
    # A reboot-lost monitor posts one notice naming its recovery; a re-read
    # never posts twice.
    notifications = load_notifications()
    assert len(notifications) == 1
    assert notifications[0].sender == "monitor"
    assert notifications[0].dedup_key == "reboot-lost:proj:aaa"
    assert "sase monitor resume" in notifications[0].notes[2]
    record_again = MonitorRecord.from_record(record_from_disk(monitor_dir))
    stop_monitor(record_again)
    assert len(load_notifications()) == 1


def test_list_monitors_reconciles_dead_supervisors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monitor_dir = make_starter_agent(
        "proj",
        "20260812120000",
        "acme--mon",
        agent_session="acme",
        agent_session_role="monitor",
        monitor_id="aaa",
        monitor_state="running",
        monitor_command="sleep 60",
        monitor_stop_status="MONITORED",
        pid=DEAD_PID,
    )
    patch_project_records(monkeypatch, [monitor_dir])

    records = list_monitors(project="proj")

    assert [record.monitor_state for record in records] == ["failed"]
    assert (Path(monitor_dir) / "done.json").exists()


def test_reconcile_dead_supervisors_leaves_healthy_running_monitors_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    child = subprocess.Popen(["sleep", "30"])
    monitor_dir = make_starter_agent(
        "proj",
        "20260812120000",
        "acme--mon",
        agent_session="acme",
        agent_session_role="monitor",
        monitor_id="aaa",
        monitor_state="running",
        monitor_command="sleep 60",
        monitor_stop_status="MONITORED",
        pid=child.pid,
    )
    patch_project_records(monkeypatch, [monitor_dir])

    try:
        reconciled = reconcile_dead_supervisors(project="proj")

        assert reconciled == []
        assert not (Path(monitor_dir) / "done.json").exists()
        meta = json.loads((Path(monitor_dir) / "agent_meta.json").read_text())
        assert meta["monitor_state"] == "running"
    finally:
        os.kill(child.pid, signal.SIGKILL)
        child.wait()


def test_should_reconcile_dead_supervisor_skips_proc_lookup_for_terminal_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The cheap state, start-time, and pid rejects must run before any proc I/O."""
    import sase.monitor.reconcile as reconcile_module
    from sase.monitor.reconcile import should_reconcile_dead_supervisor

    calls: list[str] = []

    def fake_lookup(monitor_id: str, *, snapshot: object | None = None) -> bool:
        del snapshot
        calls.append(monitor_id)
        return False

    for name in ("named_proc_owns", "named_proc_is_settling_monitor"):
        monkeypatch.setattr(reconcile_module, name, fake_lookup)

    settled_record = _make_monitor_record(
        monitor_state="completed", settled=True, pid=DEAD_PID
    )
    assert should_reconcile_dead_supervisor(settled_record) is False

    fresh_pidless_record = _make_monitor_record(
        monitor_state="running", pid=None, started_at=datetime.now(UTC)
    )
    assert should_reconcile_dead_supervisor(fresh_pidless_record) is False

    for state in ("running", "completed"):
        live_record = _make_monitor_record(monitor_state=state, pid=os.getpid())
        assert should_reconcile_dead_supervisor(live_record) is False

    assert calls == []

    unfinished_record = _make_monitor_record(monitor_state="completed", pid=DEAD_PID)
    assert should_reconcile_dead_supervisor(unfinished_record) is True
    assert calls == ["aaa"]


def _make_monitor_record(**overrides: object) -> MonitorRecord:
    base: dict[str, object] = {
        "monitor_id": "aaa",
        "member_agent_name": "acme--mon",
        "lane": "acme",
        "project_name": "proj",
        "artifacts_dir": "/tmp/does-not-matter",
        "timestamp": "20260812120000",
        "command": "sleep 60",
        "cwd": "/work",
        "reason": "",
        "label": "",
        "start_status": "MONITORED",
        "stop_status": "MONITORED",
        "timeout_seconds": 0.0,
        "tail_lines": 0,
        "monitor_state": "running",
        "pid": 12345,
    }
    base.update(overrides)
    return MonitorRecord(**base)  # type: ignore[arg-type]


def _kill_process_group(pgid: int) -> None:
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        return


def _wait_for_process_group_gone(pgid: int) -> None:
    for _ in range(50):
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.02)  # sase-test-wait: wait for the killed process group to vanish
    raise AssertionError(f"process group {pgid} is still alive")
