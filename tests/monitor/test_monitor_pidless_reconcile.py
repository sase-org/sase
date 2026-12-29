"""A running monitor whose supervisor never reported a pid settles as ``lost``."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import sase.monitor.reconcile as reconcile_module
import sase.monitor.store as store_module
import sase.procs._submission_reconcile as proc_reconcile_module
from sase.monitor.models import MonitorRecord
from sase.monitor.reconcile import should_reconcile_dead_supervisor
from sase.monitor.settlement import LOST_FOLLOWUP_ERROR
from sase.monitor.start import MONITOR_WORKSPACE_CLAIM_WORKFLOW
from sase.monitor.store import list_monitors, reconcile_dead_supervisors, stop_monitor
from sase.monitor.store_lane import (
    active_monitor_for_lane,
    monitor_blocking_start_for_lane,
)
from sase.monitor.transaction import MONITOR_START_ACK_TIMEOUT_SECONDS
from sase.procs.models import (
    PROC_LIFECYCLE_NAMED_PROC,
    PROC_WIRE_SCHEMA_VERSION,
    Proc,
    ProcReserve,
    ProcStoreSnapshot,
)
from sase.procs.runtime import proc_request_sidecar_path, write_json_atomic
from sase.procs.store import get_proc, reserve_proc
from sase.running_field import WorkspaceClaim, get_claimed_workspaces

from ._fixtures import (
    DEAD_PID,
    make_starter_agent,
    patch_project_records,
    record_from_disk,
    write_project_file,
)

MONITOR_ID = "abc123def456"
NOW = datetime(2026, 8, 12, 18, 0, tzinfo=UTC)
LONG_AGO = NOW - timedelta(days=30)
NO_PROCS = ProcStoreSnapshot(schema_version=PROC_WIRE_SCHEMA_VERSION)


@pytest.fixture(autouse=True)
def _sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.delenv("SASE_AGENT_NAME", raising=False)
    _set_clock(monkeypatch, booted=LONG_AGO)


def _set_clock(monkeypatch: pytest.MonkeyPatch, *, booted: datetime) -> None:
    """Pin the clock and the last restart, so no host uptime leaks in."""
    monkeypatch.setattr(reconcile_module, "_utc_now", lambda: NOW)
    monkeypatch.setattr(reconcile_module, "current_boot_time_utc", lambda: booted)


def _make_monitor(*, started: datetime, **meta: object) -> str:
    fields: dict[str, object] = {
        "agent_session": "acme",
        "agent_session_role": "monitor",
        "monitor_id": MONITOR_ID,
        "proc_id": MONITOR_ID,
        "monitor_state": "running",
        "monitor_settled": False,
        "monitor_command": "just check",
        "monitor_cwd": "/work",
        "monitor_stop_status": "TESTED",
        "monitor_next_action": "fix the failure",
        "monitor_continuation_protocol": "records_v1",
        "run_started_at": started.isoformat(),
        "cl_name": "acme",
        "workspace_num": 3,
        "workspace_dir": "/work",
        "pid": None,
    }
    fields.update(meta)
    artifacts_dir = make_starter_agent("proj", "20260812120000", "acme--mon", **fields)
    (Path(artifacts_dir) / "workflow_state.json").write_text(
        json.dumps({"workflow_name": "run", "status": "running", "steps": []}),
        encoding="utf-8",
    )
    return artifacts_dir


def _record(artifacts_dir: str) -> MonitorRecord:
    return MonitorRecord.from_record(record_from_disk(artifacts_dir))


def _proc_row(status: str) -> ProcStoreSnapshot:
    return ProcStoreSnapshot(
        schema_version=PROC_WIRE_SCHEMA_VERSION,
        procs=[
            Proc(
                proc_id=MONITOR_ID,
                label="just check",
                kind="command",
                status=status,
                command=["true"],
                cwd="/work",
                origin="monitor",
                created_at=NOW.isoformat(),
                log_path="/work/log",
                lifecycle=PROC_LIFECYCLE_NAMED_PROC,
            )
        ],
    )


def _fields(artifacts_dir: str, name: str) -> dict[str, object]:
    data = json.loads((Path(artifacts_dir) / name).read_text("utf-8"))
    assert isinstance(data, dict)
    return data


@pytest.mark.parametrize(
    ("age", "booted", "expected"),
    [
        pytest.param(59, LONG_AGO, False, id="still-starting"),
        pytest.param(60, LONG_AGO, True, id="past-the-startup-grace"),
        pytest.param(30, NOW - timedelta(seconds=10), True, id="from-an-earlier-boot"),
        pytest.param(-30, LONG_AGO, False, id="clock-moved-back"),
    ],
)
def test_startup_window_decides_a_missing_pid(
    age: int, booted: datetime, expected: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_clock(monkeypatch, booted=booted)
    record = _record(_make_monitor(started=NOW - timedelta(seconds=age)))

    assert should_reconcile_dead_supervisor(record, snapshot=NO_PROCS) is expected


def test_the_startup_window_outlasts_the_start_acknowledgement() -> None:
    assert reconcile_module._STARTUP_GRACE_SECONDS > MONITOR_START_ACK_TIMEOUT_SECONDS


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("pending", False),
        ("running", False),
        ("settling", False),
        ("success", True),
        ("error", True),
        ("killed", True),
    ],
)
def test_the_proc_layer_keeps_the_monitors_it_is_still_settling(
    status: str, expected: bool
) -> None:
    record = _record(_make_monitor(started=LONG_AGO))

    assert (
        should_reconcile_dead_supervisor(record, snapshot=_proc_row(status)) is expected
    )


@pytest.mark.parametrize("state", ["staged", "held", "from-a-newer-version"])
def test_states_without_a_supervisor_are_never_settled(state: str) -> None:
    artifacts_dir = _make_monitor(started=LONG_AGO, monitor_state=state)

    assert should_reconcile_dead_supervisor(_record(artifacts_dir)) is False


def test_an_unreadable_start_time_leaves_the_monitor_alone() -> None:
    from dataclasses import replace

    wire = record_from_disk(_make_monitor(started=LONG_AGO, run_started_at="soon"))
    # The artifact timestamp is the fallback, so it has to be unreadable too.
    assert MonitorRecord.from_record(wire).started_at is not None
    record = MonitorRecord.from_record(replace(wire, timestamp="not-a-timestamp"))

    assert record.started_at is None
    assert should_reconcile_dead_supervisor(record) is False


def test_the_start_time_falls_back_to_the_artifact_timestamp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.core.time import get_timezone

    record = _record(_make_monitor(started=LONG_AGO, run_started_at=None))

    assert record.started_at == datetime(2026, 8, 12, 12, 0, tzinfo=get_timezone())


def test_a_lost_start_settles_without_launching_signaling_or_releasing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sase.monitor._settlement_followup as settlement_module

    claim = WorkspaceClaim(
        3,
        MONITOR_WORKSPACE_CLAIM_WORKFLOW,
        "acme",
        pid=os.getpid(),
        artifacts_timestamp="20260812120000",
    )
    project_file = write_project_file("proj", running_claims=[claim])
    artifacts_dir = _make_monitor(started=LONG_AGO, monitor_pgid=12345)
    patch_project_records(monkeypatch, [artifacts_dir])
    monkeypatch.setattr(
        settlement_module,
        "launch_followup_agent",
        lambda *_a, **_k: pytest.fail("a lost monitor launched its follow-up"),
    )
    monkeypatch.setattr(
        os, "killpg", lambda *_a: pytest.fail("a lost monitor was signaled")
    )

    [record] = reconcile_dead_supervisors(project="proj")

    assert record.monitor_state == "lost"
    assert record.is_terminal
    done = _fields(artifacts_dir, "done.json")
    assert "never reported a process id" in str(done["error"])
    assert done["monitor_followup_outcome"] == "not-launchable"
    meta = _fields(artifacts_dir, "agent_meta.json")
    assert meta["monitor_followup_error"] == LOST_FOLLOWUP_ERROR
    assert _fields(artifacts_dir, "workflow_state.json")["status"] == "completed"
    assert [
        (kept.workspace_num, kept.pid) for kept in get_claimed_workspaces(project_file)
    ] == [(3, os.getpid())]
    assert reconcile_dead_supervisors(project="proj") == []


def test_listing_settles_a_monitor_the_bounded_sweep_cannot_see(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The sweep reads 1,000 active rows of every kind; old monitors rank lower."""
    artifacts_dir = _make_monitor(started=LONG_AGO)
    patch_project_records(monkeypatch, [artifacts_dir])
    monkeypatch.setattr(store_module, "_reconciliation_project_records", lambda _p: [])
    assert reconcile_dead_supervisors(project="proj") == []

    [listed] = list_monitors(project="proj")

    assert listed.monitor_state == "lost"
    assert listed.is_terminal
    assert (Path(artifacts_dir) / "done.json").exists()


@pytest.mark.parametrize("pid", [None, DEAD_PID], ids=["no-pid", "pre-reboot-pid"])
def test_a_start_settles_the_lost_monitor_and_takes_the_lane(
    pid: int | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A start treats a missing pid like a supervisor from an earlier boot."""
    monkeypatch.setattr(reconcile_module, "_current_boot_id", lambda: "new-boot")
    artifacts_dir = _make_monitor(
        started=LONG_AGO, pid=pid, monitor_supervisor_identity="old-boot:1"
    )
    patch_project_records(monkeypatch, [artifacts_dir])

    assert monitor_blocking_start_for_lane("proj", "acme") is None

    assert _fields(artifacts_dir, "done.json")["monitor_state"] == "lost"


def test_a_monitor_that_is_still_starting_blocks_another_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts_dir = _make_monitor(started=NOW)
    patch_project_records(monkeypatch, [artifacts_dir])

    blocking = monitor_blocking_start_for_lane("proj", "acme")

    assert blocking is not None
    assert blocking.monitor_state == "running"
    assert not (Path(artifacts_dir) / "done.json").exists()


def test_the_lane_has_no_active_monitor_after_settling_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_project_records(monkeypatch, [_make_monitor(started=LONG_AGO)])

    assert active_monitor_for_lane("proj", "acme") is None


def test_stopping_settles_a_dead_start_and_spares_a_live_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts_dir = _make_monitor(started=NOW)
    patch_project_records(monkeypatch, [artifacts_dir])
    record = _record(artifacts_dir)

    assert stop_monitor(record).monitor_state == "running"
    assert not (Path(artifacts_dir) / "done.json").exists()

    monkeypatch.setattr(
        reconcile_module, "_utc_now", lambda: NOW + timedelta(minutes=5)
    )
    assert stop_monitor(record).monitor_state == "lost"


@pytest.mark.parametrize("restarted", [False, True])
def test_a_start_reserved_before_a_restart_settles_its_monitor_as_lost(
    restarted: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row no supervisor claimed is a launch failure only on the same boot."""
    import sase.monitor._proc_adapter_followup as proc_adapter_module

    launched: list[str] = []

    def launch(artifacts_dir: str, meta: dict[str, object], **_kwargs: object) -> bool:
        launched.append(artifacts_dir)
        meta["monitor_followup_agent"] = "acme--1"
        return True

    monkeypatch.setattr(proc_adapter_module, "launch_followup_agent", launch)
    write_project_file("proj")
    reserved_at = datetime.now(UTC) - timedelta(minutes=10)
    artifacts_dir = _make_monitor(started=reserved_at, monitor_cwd=str(tmp_path))
    patch_project_records(monkeypatch, [artifacts_dir])
    reserve_proc(
        ProcReserve(
            proc_id=MONITOR_ID,
            label="just check",
            argv=["true"],
            cwd=str(tmp_path),
            created_at=reserved_at.isoformat().replace("+00:00", "Z"),
            log_path=str(Path(artifacts_dir) / "live_reply.md"),
            request_fingerprint="fingerprint",
            reserved_by="test",
            origin="monitor",
        )
    )
    write_json_atomic(
        proc_request_sidecar_path(MONITOR_ID),
        {"artifacts_dir": artifacts_dir, "followup": {"kind": "monitor"}},
    )
    booted = reserved_at + timedelta(minutes=5 if restarted else -5)
    monkeypatch.setattr(proc_reconcile_module, "current_boot_time_utc", lambda: booted)

    [listed] = list_monitors(project="proj")

    proc = get_proc(MONITOR_ID)
    assert proc is not None
    reason = (proc.result or {}).get("termination_reason")
    if restarted:
        assert (listed.monitor_state, reason) == ("lost", "reboot")
        assert launched == []
    else:
        assert (listed.monitor_state, reason) == ("failed", "launch-failure")
        assert launched == [artifacts_dir]
