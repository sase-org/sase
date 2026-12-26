"""Reboot-lost monitors notify, and pure sleep monitors re-arm.

Covers phase ``lost-monitors``: a pure ``sleep <duration>`` monitor past its
deadline settles completed and launches its follow-up once; before the
deadline it waits; a non-sleep monitor stays lost with one notice; repeated
reads are idempotent.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from sase.monitor.models import MonitorRecord
from sase.monitor.store import stop_monitor
from sase.notifications.store import load_notifications
from tests.monitor._fixtures import (
    DEAD_PID,
    make_starter_agent,
    patch_project_records,
    record_from_disk,
    write_project_file,
)


@pytest.fixture(autouse=True)
def _sandbox_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))


def _make_reboot_lost(
    monkeypatch: pytest.MonkeyPatch,
    *,
    name: str,
    command: str,
    start_offset_s: float,
    monitor_id: str = "aaa",
) -> str:
    import sase.monitor.reconcile as reconcile_module

    start = (datetime.now(UTC) - timedelta(seconds=start_offset_s)).isoformat()
    monitor_dir = make_starter_agent(
        "proj",
        f"20260812{name}",
        "acme--mon",
        agent_session="acme",
        agent_session_role="monitor",
        monitor_id=monitor_id,
        monitor_state="running",
        monitor_command=command,
        monitor_stop_status="MONITORED",
        monitor_next_action="fix it",
        monitor_supervisor_identity="old-boot:123",
        monitor_pgid=12345,
        pid=DEAD_PID,
        run_started_at=start,
        cl_name="acme",
    )
    patch_project_records(monkeypatch, [monitor_dir])
    monkeypatch.setattr(reconcile_module, "_current_boot_id", lambda: "new-boot")
    return monitor_dir


def test_pure_sleep_past_deadline_completes_and_launches_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sase.monitor._settlement_followup as settlement_module

    monitor_dir = _make_reboot_lost(
        monkeypatch, name="120001", command="sleep 600", start_offset_s=700
    )
    calls: list[str] = []

    def fake_launch(artifacts_dir: str, meta: dict, **kwargs) -> bool:  # type: ignore[no-untyped-def]
        calls.append(artifacts_dir)
        meta["monitor_followup_agent"] = "acme--next"
        return True

    monkeypatch.setattr(settlement_module, "launch_followup_agent", fake_launch)
    record = MonitorRecord.from_record(record_from_disk(monitor_dir))
    result = stop_monitor(record)
    assert result.monitor_state == "completed"
    assert result.followup_outcome == "launched"
    done = json.loads((Path(monitor_dir) / "done.json").read_text())
    assert done["monitor_state"] == "completed"
    assert done["monitor_termination_reason"] == "reboot"
    assert done["monitor_rearmed_after_reboot"] is True
    assert load_notifications() == []
    # Second read launches nothing more.
    record_again = MonitorRecord.from_record(record_from_disk(monitor_dir))
    stop_monitor(record_again)
    assert calls == [monitor_dir]


def test_pure_sleep_before_deadline_waits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monitor_dir = _make_reboot_lost(
        monkeypatch, name="120002", command="sleep 600", start_offset_s=100
    )
    record = MonitorRecord.from_record(record_from_disk(monitor_dir))
    result = stop_monitor(record)
    assert result.monitor_state == "running"
    assert not (Path(monitor_dir) / "done.json").exists()
    assert load_notifications() == []


def test_non_sleep_stays_lost_with_one_notice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monitor_dir = _make_reboot_lost(
        monkeypatch, name="120003", command="just check-full", start_offset_s=700
    )
    record = MonitorRecord.from_record(record_from_disk(monitor_dir))
    result = stop_monitor(record)
    assert result.monitor_state == "lost"
    assert result.followup_outcome == "not-launchable"
    notifications = load_notifications()
    assert len(notifications) == 1
    assert "sase monitor show" in notifications[0].notes[2]
    assert not any("monitor resume" in note for note in notifications[0].notes)
    record_again = MonitorRecord.from_record(record_from_disk(monitor_dir))
    stop_monitor(record_again)
    assert len(load_notifications()) == 1


def test_sleep_with_extra_args_stays_lost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monitor_dir = _make_reboot_lost(
        monkeypatch, name="120004", command="sleep 600; echo hi", start_offset_s=700
    )
    record = MonitorRecord.from_record(record_from_disk(monitor_dir))
    result = stop_monitor(record)
    assert result.monitor_state == "lost"
    assert len(load_notifications()) == 1
