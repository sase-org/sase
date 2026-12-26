"""A watched command that a shutdown cuts off is lost to the restart, not stopped."""

from __future__ import annotations

import json
import os
import signal
import time
from pathlib import Path

import pytest

from sase.ace.hooks.processes import is_process_running
from sase.monitor.start import StartMonitorRequest, start_monitor
from sase.notifications.store import load_notifications
from sase.procs import get_proc, reconcile_running_procs, submission
from tests.monitor._fixtures import (
    make_starter_agent,
    patch_project_records,
    wait_for_done,
    write_project_file,
)


def test_shutdown_leaves_the_monitor_for_the_next_boot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.delenv("SASE_AGENT_NAME", raising=False)
    write_project_file("proj")
    starter = make_starter_agent(
        "proj",
        "20260812120000",
        "acme--0",
        agent_session="acme",
        model="claude-sonnet-5",
        workspace_dir=str(tmp_path),
        workspace_num=0,
        pid=os.getpid(),
        cl_name="acme",
    )
    patch_project_records(monkeypatch, [starter])
    record = start_monitor(
        StartMonitorRequest(
            command="echo started; sleep 60",
            reason="watch something",
            timeout_seconds=120.0,
            cwd=str(tmp_path),
            project_name="proj",
            start_status="MONITORING",
            stop_status="MONITORED",
            lane="acme",
            inherit_lane_workspace_claim=False,
        )
    )
    assert record.pid is not None

    os.kill(record.pid, signal.SIGTERM)
    deadline = time.monotonic() + 20
    while is_process_running(record.pid):
        assert time.monotonic() < deadline
        time.sleep(0.02)  # sase-test-wait: polls a real supervisor

    monitor_dir = Path(record.artifacts_dir)
    row = get_proc(record.monitor_id)
    assert row is not None and row.status == "running"
    assert not (monitor_dir / "done.json").exists()
    meta = json.loads((monitor_dir / "agent_meta.json").read_text())
    assert meta["monitor_state"] == "running"

    monkeypatch.setattr(submission, "supervisor_from_previous_boot", lambda _id: True)
    reconcile_running_procs()

    assert wait_for_done(str(monitor_dir))["monitor_state"] == "lost"
    [notice] = load_notifications()
    assert "lost to a reboot" in notice.notes[0]
    assert "sase monitor show" in notice.notes[2]
    assert not any("monitor resume" in note for note in notice.notes)
