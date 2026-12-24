"""Launch proofs and bead status settle reservations before grants retire."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import sase.scripts._bead_task_triage_admission as admission
from sase.bead import approved_launch as api
from sase.bead import work_liveness
from sase.bead.model import Status
from sase.feature_flags.snapshot import override_flags
from tests._axe_chop_bead_task_triage_admission_helpers import (
    BEAD,
    PROJECT,
    add_grant,
    admission_stubs_fixture,  # noqa: F401 (registers the admission fixture)
    agent_record,
    fresh_report,
    open_task,
    run_tick,
)
from tests._axe_chop_bead_task_triage_helpers import patch_project


@pytest.mark.parametrize("failure", ["walk", "liveness", "marker"])
def test_failed_proof_scan_inhibits_submission_until_healthy_tick(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
    failure: str,
) -> None:
    _admission_stubs.issues.append(open_task())
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    fresh_report()

    def _fail(*_args: Any) -> None:
        raise OSError("scan failed")

    with monkeypatch.context() as patch, override_flags(approved_launch=True):
        if failure == "walk":
            patch.setattr(admission, "_launch_fact_records", _fail)
        elif failure == "liveness":
            patch.setattr(work_liveness, "live_bead_owners", _fail)
        else:
            # The owner filter skips this record, but its marker is unreadable.
            record = SimpleNamespace(workflow_dir_name="workflow-test", agent_meta=None)
            patch.setattr(admission, "_launch_fact_records", lambda _: [record])
        run_tick(gate_home)
        with pytest.raises(RuntimeError, match="launch proof scan failed"):
            admission.collect_dry_run_input([(PROJECT, gate_home)])

    assert _admission_stubs.submitted == []
    assert api.reservation(PROJECT, "req-1") is None

    with override_flags(approved_launch=True):
        run_tick(gate_home)

    assert _admission_stubs.submitted == [(PROJECT, BEAD)]


def test_dry_run_surfaces_failed_fact_scan(_admission_stubs) -> None:
    add_grant()
    _admission_stubs.scan.side_effect = OSError("unavailable")
    with pytest.raises(RuntimeError, match="launch proof scan failed: unavailable"):
        admission.collect_dry_run_input([(PROJECT, Path("/unused"))])


def test_proven_launch_marks_launched_and_retires_grant(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    _admission_stubs.issues.append(open_task())
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    fresh_report()

    with override_flags(approved_launch=True):
        run_tick(gate_home)

    assert api.reservation(PROJECT, "req-1")["state"] == "submitted"
    _admission_stubs.records.append(agent_record())

    with override_flags(approved_launch=True):
        result = run_tick(gate_home)

    assert len(_admission_stubs.submitted) == 1
    assert result.counters.get("admission_retired") == 1
    assert api.reservation(PROJECT, "req-1")["state"] == "launched"
    (grant,) = api.status()["grants"]
    assert grant["state"] == "retired"


@pytest.mark.parametrize("with_live_hit", [False, True])
def test_in_progress_bead_proves_without_live_agent(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
    with_live_hit: bool,
) -> None:
    task = open_task()
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    fresh_report()
    _admission_stubs.issues.append(task)

    with override_flags(approved_launch=True):
        first = run_tick(gate_home)

    assert first.counters.get("admitted") == 1
    assert len(_admission_stubs.submitted) == 1
    reservation = api.reservation(PROJECT, "req-1")
    assert reservation is not None
    assert reservation["state"] == "submitted"
    assert reservation["proc_id"] == "proc-1"
    assert sum(row["count"] for row in api.status()["daily_counts"]) == 1

    task.status = Status.IN_PROGRESS
    if with_live_hit:
        _admission_stubs.records.append(agent_record())
    with override_flags(approved_launch=True):
        result = run_tick(gate_home)

    assert len(_admission_stubs.submitted) == 1
    assert result.counters.get("admission_retired") == 1
    reservation = api.reservation(PROJECT, "req-1")
    assert reservation is not None
    assert reservation["state"] == "launched"
    assert reservation["proc_id"] == "proc-1"
    (grant,) = api.status()["grants"]
    assert grant["state"] == "retired"
    assert sum(row["count"] for row in api.status()["daily_counts"]) == 1

    with override_flags(approved_launch=True):
        rerun = run_tick(gate_home)

    assert len(_admission_stubs.submitted) == 1
    assert "admitted" not in rerun.counters
    assert "admission_retired" not in rerun.counters
    assert api.reservation(PROJECT, "req-1")["state"] == "launched"
    assert api.status()["grants"][0]["state"] == "retired"
    assert sum(row["count"] for row in api.status()["daily_counts"]) == 1


def test_closed_bead_without_proof_releases_reservation_and_retires_grant(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    task = open_task()
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    fresh_report()
    _admission_stubs.issues.append(task)

    with override_flags(approved_launch=True):
        first = run_tick(gate_home)

    assert first.counters.get("admitted") == 1
    assert api.reservation(PROJECT, "req-1")["state"] == "submitted"

    task.status = Status.CLOSED
    dry_run_input = admission.collect_dry_run_input([(PROJECT, Path("/unused"))])
    assert dry_run_input["launch_proofs"] == [
        {
            "project": PROJECT,
            "bead_id": BEAD,
            "live_agent_named_bead": False,
            "done_marker_exists": False,
        }
    ]

    with override_flags(approved_launch=True):
        result = run_tick(gate_home)

    assert len(_admission_stubs.submitted) == 1
    assert result.counters.get("admission_retired") == 1
    assert api.reservation(PROJECT, "req-1")["state"] == "released"
    (grant,) = api.status()["grants"]
    assert grant["state"] == "retired"
    assert sum(row["count"] for row in api.status()["daily_counts"]) == 1

    with override_flags(approved_launch=True):
        rerun = run_tick(gate_home)

    assert "admission_retired" not in rerun.counters
    assert api.reservation(PROJECT, "req-1")["state"] == "released"
    assert api.status()["grants"][0]["state"] == "retired"


def test_closed_bead_with_live_worker_marks_launched(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    task = open_task()
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    fresh_report()
    _admission_stubs.issues.append(task)

    with override_flags(approved_launch=True):
        run_tick(gate_home)

    task.status = Status.CLOSED
    _admission_stubs.records.append(agent_record())
    with override_flags(approved_launch=True):
        result = run_tick(gate_home)

    assert len(_admission_stubs.submitted) == 1
    assert result.counters.get("admission_retired") == 1
    assert api.reservation(PROJECT, "req-1")["state"] == "launched"
    assert api.status()["grants"][0]["state"] == "retired"


@pytest.mark.parametrize(
    ("final_status", "expected_reservation"),
    [
        (Status.IN_PROGRESS, "launched"),
        (Status.CLOSED, "released"),
    ],
)
def test_lost_ack_reservation_stays_sticky_then_settles_on_status_change(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
    final_status: Status,
    expected_reservation: str,
) -> None:
    task = open_task()
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    fresh_report()
    _admission_stubs.issues.append(task)

    def _lost_ack(_project: str, _request_id: str, _proc: str, _now: int) -> None:
        raise RuntimeError("ack lost")

    monkeypatch.setattr(admission, "_mark_submitted", _lost_ack)
    with override_flags(approved_launch=True):
        run_tick(gate_home)

    assert len(_admission_stubs.submitted) == 1
    assert api.reservation(PROJECT, "req-1")["state"] == "reserved"
    assert sum(row["count"] for row in api.status()["daily_counts"]) == 1

    with override_flags(approved_launch=True):
        held = run_tick(gate_home)

    assert len(_admission_stubs.submitted) == 1
    assert held.counters.get("admission_held") == 1
    assert api.reservation(PROJECT, "req-1")["state"] == "reserved"

    task.status = final_status
    with override_flags(approved_launch=True):
        settled = run_tick(gate_home)

    assert len(_admission_stubs.submitted) == 1
    assert settled.counters.get("admission_retired") == 1
    assert api.reservation(PROJECT, "req-1")["state"] == expected_reservation
    assert api.status()["grants"][0]["state"] == "retired"
    assert sum(row["count"] for row in api.status()["daily_counts"]) == 1
