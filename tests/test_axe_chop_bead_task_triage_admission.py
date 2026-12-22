"""Approved-launch admission through the bead_task_triage tick.

The flag off leaves the tick byte-for-byte unchanged. The flag on admits
granted beads end to end with fake submitters, holds each predicate, never
resubmits a launch that may have started, and proves launches before retiring
grants.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import sase.scripts._bead_task_triage_admission as admission
import sase.scripts._bead_task_triage_reconcile as task_triage
from sase.bead import approved_launch as api
from sase.bead import work_liveness
from sase.bead.model import Dependency, Status
from sase.feature_flags.snapshot import override_flags
from tests._axe_chop_bead_task_triage_admission_helpers import (
    _BEAD,
    _PROJECT,
    _admission_stubs_fixture,  # noqa: F401 (registers the admission fixture)
    _fresh_report,
    _grant,
    _open_task,
    _record,
)
from tests._axe_chop_bead_task_triage_helpers import (
    _default_task_triage_min_plus_ones,  # noqa: F401 (registers the min_plus_ones fixture)
    make_runtime,
    patch_project,
)


def _run(gate_home: Path) -> Any:
    return task_triage._run(make_runtime(gate_home))


def _reasons() -> list[dict[str, Any]]:
    stores = [(_PROJECT, Path("/nonexistent"))]
    evaluation_input = admission.collect_dry_run_input(stores)
    return api.evaluate(evaluation_input)


def test_flag_off_leaves_tick_unchanged(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    _admission_stubs.issues.append(_open_task())
    patch_project(monkeypatch, gate_home, [])
    _grant()
    _fresh_report()

    result = _run(gate_home)

    assert _admission_stubs.submitted == []
    assert "admitted" not in result.counters
    assert "admission_held" not in result.counters
    assert "admission_deferred" not in result.counters
    assert "admission_retired" not in result.counters


def test_flag_on_admits_granted_bead(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    _admission_stubs.issues.append(_open_task())
    patch_project(monkeypatch, gate_home, [])
    _grant()
    _fresh_report()

    with override_flags(approved_launch=True):
        result = _run(gate_home)

    assert result.counters.get("admitted") == 1
    assert _admission_stubs.submitted == [(_PROJECT, _BEAD)]
    reservation = api.reservation(_PROJECT, "req-1")
    assert reservation is not None
    assert reservation["state"] == "submitted"
    assert reservation["proc_id"] == "proc-1"

    with override_flags(approved_launch=True):
        rerun = _run(gate_home)

    assert _admission_stubs.submitted == [(_PROJECT, _BEAD)]
    assert rerun.counters.get("admission_held") == 1
    assert api.reservation(_PROJECT, "req-1")["state"] == "submitted"


def test_admit_counts_reason_per_grant(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    _admission_stubs.issues.append(_open_task())
    patch_project(monkeypatch, gate_home, [])
    _grant()
    _fresh_report()

    with override_flags(approved_launch=True):
        decisions = _reasons()
        result = _run(gate_home)

    assert decisions[0]["reason_text"] == "approved launch"
    assert result.counters.get("admitted") == 1


def test_blocked_bead_holds_waiting_on_blocker(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    blocked = _open_task()
    blocked.dependencies = [
        Dependency(
            issue_id=_BEAD,
            depends_on_id="sase-task.2",
            created_at="2026-01-01T00:00:00Z",
        )
    ]
    other = _open_task("sase-task.2")
    _admission_stubs.issues.extend([blocked, other])
    patch_project(monkeypatch, gate_home, [])
    _grant()
    _fresh_report()

    with override_flags(approved_launch=True):
        result = _run(gate_home)
        decisions = _reasons()

    assert result.counters.get("admission_held") == 1
    assert _admission_stubs.submitted == []
    assert decisions[0]["reason_text"] == "waiting on sase-task.2"


def test_closed_bead_retires_grant(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    task = _open_task()
    task.status = Status.CLOSED
    _admission_stubs.issues.append(task)
    patch_project(monkeypatch, gate_home, [])
    _grant()
    _fresh_report()

    with override_flags(approved_launch=True):
        result = _run(gate_home)

    assert result.counters.get("admission_retired") == 1
    (grant,) = api.status()["grants"]
    assert grant["state"] == "retired"
    assert _admission_stubs.submitted == []
    (grant,) = api.status()["grants"]
    assert grant["state"] == "retired"


def test_revoked_grant_never_submits(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    _admission_stubs.issues.append(_open_task())
    patch_project(monkeypatch, gate_home, [])
    _grant()
    api.revoke(_PROJECT, "req-1")
    _fresh_report()

    with override_flags(approved_launch=True):
        result = _run(gate_home)

    assert _admission_stubs.submitted == []
    assert "admitted" not in result.counters


def test_paused_admission_holds(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    _admission_stubs.issues.append(_open_task())
    patch_project(monkeypatch, gate_home, [])
    _grant()
    _fresh_report()
    api.pause("drill")

    with override_flags(approved_launch=True):
        result = _run(gate_home)
        decisions = _reasons()

    assert result.counters.get("admission_held") == 1
    assert _admission_stubs.submitted == []
    assert decisions[0]["reason_text"] == "admission paused"


@pytest.mark.parametrize(
    ("report", "reason"),
    [
        ({"intake": "off", "unreviewed": 0}, "source paused"),
        ({"intake": "tripped", "unreviewed": 0}, "source tripped"),
        ({"intake": "on", "unreviewed": 8}, "review backlog"),
    ],
)
def test_source_holds(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
    report: dict[str, Any],
    reason: str,
) -> None:
    _admission_stubs.issues.append(_open_task())
    patch_project(monkeypatch, gate_home, [])
    _grant()
    _fresh_report(**report)

    with override_flags(approved_launch=True):
        result = _run(gate_home)
        decisions = _reasons()

    assert result.counters.get("admission_held") == 1
    assert _admission_stubs.submitted == []
    assert decisions[0]["reason_text"] == reason


def test_stale_report_holds_source_unknown(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    _admission_stubs.issues.append(_open_task())
    patch_project(monkeypatch, gate_home, [])
    _grant()
    api.report_source(
        "bob-tag",
        intake="on",
        unreviewed=0,
        observed_at=api.current_time_unix() - 3600,
    )

    with override_flags(approved_launch=True):
        result = _run(gate_home)
        decisions = _reasons()

    assert result.counters.get("admission_held") == 1
    assert _admission_stubs.submitted == []
    assert decisions[0]["reason_text"] == "source unknown"


def test_missing_report_holds_source_unknown(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    _admission_stubs.issues.append(_open_task())
    patch_project(monkeypatch, gate_home, [])
    _grant()

    with override_flags(approved_launch=True):
        result = _run(gate_home)

    assert result.counters.get("admission_held") == 1
    assert _admission_stubs.submitted == []


def test_daily_cap_holds(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    import sase.bead.config as bead_config

    _admission_stubs.issues.append(_open_task())
    patch_project(monkeypatch, gate_home, [])
    _grant()
    _fresh_report()
    monkeypatch.setattr(bead_config, "get_approved_launch_daily_cap", lambda: 0)

    with override_flags(approved_launch=True):
        result = _run(gate_home)
        decisions = _reasons()

    assert result.counters.get("admission_held") == 1
    assert _admission_stubs.submitted == []
    assert decisions[0]["reason_text"] == "daily cap reached"


def test_tick_cap_defers_without_hold(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    import sase.bead.config as bead_config

    _admission_stubs.issues.append(_open_task())
    patch_project(monkeypatch, gate_home, [])
    _grant()
    _fresh_report()
    monkeypatch.setattr(bead_config, "get_approved_launch_tick_cap", lambda: 0)

    with override_flags(approved_launch=True):
        result = _run(gate_home)
        decisions = _reasons()

    assert result.counters.get("admission_deferred") == 1
    assert result.counters.get("admission_held") is None
    assert _admission_stubs.submitted == []
    assert decisions[0]["reason_text"] == "tick cap reached"


def test_two_grants_share_one_tick_cap(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    import sase.bead.config as bead_config

    _admission_stubs.issues.extend([_open_task(), _open_task("sase-task.2")])
    patch_project(monkeypatch, gate_home, [])
    _grant()
    _grant(bead_id="sase-task.2", request_id="req-2")
    _fresh_report()
    monkeypatch.setattr(bead_config, "get_approved_launch_tick_cap", lambda: 1)

    with override_flags(approved_launch=True):
        result = _run(gate_home)

    # The first evaluation admits grant 1; the re-evaluation with the pass
    # at cap defers both (core checks the tick cap before reservations).
    assert result.counters.get("admitted") == 1
    assert result.counters.get("admission_deferred") == 2
    assert len(_admission_stubs.submitted) == 1


def test_unknown_submit_stops_tick_and_never_retries_reserved_request(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    _admission_stubs.issues.extend([_open_task(), _open_task("sase-task.2")])
    patch_project(monkeypatch, gate_home, [])
    _grant()
    _grant(bead_id="sase-task.2", request_id="req-2")
    _fresh_report()
    real_status = admission.status
    calls = {"status": 0}

    def _status_fails_after_first_attempt():
        calls["status"] += 1
        if calls["status"] >= 2:
            raise RuntimeError("journal unavailable after submit")
        return real_status()

    def _record_then_lose_reply(
        project: str, bead_id: str, before_submit: Callable[[str], None]
    ) -> Any:
        before_submit("proc-lost")
        _admission_stubs.submitted.append((project, bead_id))
        raise RuntimeError("submit reply lost")

    monkeypatch.setattr(admission, "status", _status_fails_after_first_attempt)
    monkeypatch.setattr(admission, "_submit_task_launch", _record_then_lose_reply)
    with override_flags(approved_launch=True):
        _run(gate_home)

    assert _admission_stubs.submitted == [(_PROJECT, _BEAD)]
    assert api.reservation(_PROJECT, "req-1")["state"] == "reserved"
    assert api.reservation(_PROJECT, "req-2") is None

    monkeypatch.setattr(admission, "status", real_status)
    monkeypatch.setattr(
        admission,
        "_submit_task_launch",
        lambda project, bead_id, _before_submit: (
            _admission_stubs.submitted.append((project, bead_id))
            or SimpleNamespace(proc_id="proc-recovery")
        ),
    )
    with override_flags(approved_launch=True):
        _run(gate_home)

    assert _admission_stubs.submitted.count((_PROJECT, _BEAD)) == 1
    assert api.reservation(_PROJECT, "req-1")["state"] == "reserved"


def test_lost_submit_reply_consumes_tick_cap(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    import sase.bead.config as bead_config

    _admission_stubs.issues.extend([_open_task(), _open_task("sase-task.2")])
    patch_project(monkeypatch, gate_home, [])
    _grant()
    _grant(bead_id="sase-task.2", request_id="req-2")
    _fresh_report()
    monkeypatch.setattr(bead_config, "get_approved_launch_tick_cap", lambda: 1)

    def _record_then_lose_reply(
        project: str, bead_id: str, before_submit: Callable[[str], None]
    ) -> Any:
        before_submit("proc-lost")
        _admission_stubs.submitted.append((project, bead_id))
        raise RuntimeError("reply lost")

    monkeypatch.setattr(admission, "_submit_task_launch", _record_then_lose_reply)
    with override_flags(approved_launch=True):
        _run(gate_home)

    assert _admission_stubs.submitted == [(_PROJECT, _BEAD)]
    assert api.reservation(_PROJECT, "req-1")["state"] == "reserved"
    assert api.reservation(_PROJECT, "req-2") is None


@pytest.mark.parametrize("failure", ["walk", "liveness", "marker"])
def test_failed_proof_scan_inhibits_submission_until_healthy_tick(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
    failure: str,
) -> None:
    _admission_stubs.issues.append(_open_task())
    patch_project(monkeypatch, gate_home, [])
    _grant()
    _fresh_report()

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
        _run(gate_home)
        with pytest.raises(RuntimeError, match="launch proof scan failed"):
            admission.collect_dry_run_input([(_PROJECT, gate_home)])

    assert _admission_stubs.submitted == []
    assert api.reservation(_PROJECT, "req-1") is None

    with override_flags(approved_launch=True):
        _run(gate_home)

    assert _admission_stubs.submitted == [(_PROJECT, _BEAD)]


def test_dry_run_surfaces_failed_fact_scan(_admission_stubs) -> None:
    _grant()
    _admission_stubs.scan.side_effect = OSError("unavailable")
    with pytest.raises(RuntimeError, match="launch proof scan failed: unavailable"):
        admission.collect_dry_run_input([(_PROJECT, Path("/unused"))])


def test_crash_between_reserve_and_submit_resumes_exactly_once(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    import sase.bead.config as bead_config

    _admission_stubs.issues.append(_open_task())
    patch_project(monkeypatch, gate_home, [])
    # The interrupted launch already paid for the only slot of the day.
    monkeypatch.setattr(bead_config, "get_approved_launch_daily_cap", lambda: 1)
    _grant()
    _fresh_report()

    def _boom(
        _project: str, _bead_id: str, _before_submit: Callable[[str], None]
    ) -> Any:
        raise RuntimeError("submitter exploded")

    with monkeypatch.context() as patch, override_flags(approved_launch=True):
        patch.setattr(admission, "_submit_task_launch", _boom)
        crashed = _run(gate_home)

    assert _admission_stubs.submitted == []
    reservation = api.reservation(_PROJECT, "req-1")
    assert reservation is not None
    assert reservation["state"] == "reserved"
    assert reservation["submit_phase"] == "preparing"
    assert "admitted" not in crashed.counters

    with override_flags(approved_launch=True):
        resumed = _run(gate_home)
        rerun = _run(gate_home)

    assert _admission_stubs.submitted == [(_PROJECT, _BEAD)]
    assert resumed.counters.get("admitted") == 1
    assert "admitted" not in rerun.counters
    reservation = api.reservation(_PROJECT, "req-1")
    assert reservation is not None
    assert reservation["state"] == "submitted"
    assert reservation["proc_id"] == "proc-1"
    assert sum(row["count"] for row in api.status()["daily_counts"]) == 1


def test_crash_between_submit_and_ack_never_resubmits(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    _admission_stubs.issues.append(_open_task())
    patch_project(monkeypatch, gate_home, [])
    _grant()
    _fresh_report()

    calls = {"marks": 0}
    real_mark = admission._mark_submitted

    def _flaky_mark(project: str, request_id: str, proc: str, now: int) -> None:
        calls["marks"] += 1
        if calls["marks"] == 1:
            raise RuntimeError("ack lost")
        real_mark(project, request_id, proc, now)

    monkeypatch.setattr(admission, "_mark_submitted", _flaky_mark)
    with override_flags(approved_launch=True):
        _run(gate_home)

    assert len(_admission_stubs.submitted) == 1
    reservation = api.reservation(_PROJECT, "req-1")
    assert reservation is not None
    assert reservation["state"] == "reserved"
    assert reservation["submit_phase"] == "submitting"
    assert reservation["proc_id"] == "proc-1"

    with override_flags(approved_launch=True):
        rerun = _run(gate_home)

    # The acknowledgement is never retried blindly: the reservation stays
    # reserved until proof (or a human resolve) moves it.
    assert len(_admission_stubs.submitted) == 1
    assert rerun.counters.get("admission_held") == 1
    assert api.reservation(_PROJECT, "req-1")["state"] == "reserved"


def test_proven_launch_marks_launched_and_retires_grant(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    _admission_stubs.issues.append(_open_task())
    patch_project(monkeypatch, gate_home, [])
    _grant()
    _fresh_report()

    with override_flags(approved_launch=True):
        _run(gate_home)

    assert api.reservation(_PROJECT, "req-1")["state"] == "submitted"
    _admission_stubs.records.append(_record())

    with override_flags(approved_launch=True):
        result = _run(gate_home)

    assert len(_admission_stubs.submitted) == 1
    assert result.counters.get("admission_retired") == 1
    assert api.reservation(_PROJECT, "req-1")["state"] == "launched"
    (grant,) = api.status()["grants"]
    assert grant["state"] == "retired"


@pytest.mark.parametrize("with_live_hit", [False, True])
def test_in_progress_bead_proves_without_live_agent(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
    with_live_hit: bool,
) -> None:
    task = _open_task()
    patch_project(monkeypatch, gate_home, [])
    _grant()
    _fresh_report()
    _admission_stubs.issues.append(task)

    with override_flags(approved_launch=True):
        first = _run(gate_home)

    assert first.counters.get("admitted") == 1
    assert len(_admission_stubs.submitted) == 1
    reservation = api.reservation(_PROJECT, "req-1")
    assert reservation is not None
    assert reservation["state"] == "submitted"
    assert reservation["proc_id"] == "proc-1"
    assert sum(row["count"] for row in api.status()["daily_counts"]) == 1

    task.status = Status.IN_PROGRESS
    if with_live_hit:
        _admission_stubs.records.append(_record())
    with override_flags(approved_launch=True):
        result = _run(gate_home)

    assert len(_admission_stubs.submitted) == 1
    assert result.counters.get("admission_retired") == 1
    reservation = api.reservation(_PROJECT, "req-1")
    assert reservation is not None
    assert reservation["state"] == "launched"
    assert reservation["proc_id"] == "proc-1"
    (grant,) = api.status()["grants"]
    assert grant["state"] == "retired"
    assert sum(row["count"] for row in api.status()["daily_counts"]) == 1

    with override_flags(approved_launch=True):
        rerun = _run(gate_home)

    assert len(_admission_stubs.submitted) == 1
    assert "admitted" not in rerun.counters
    assert "admission_retired" not in rerun.counters
    assert api.reservation(_PROJECT, "req-1")["state"] == "launched"
    assert api.status()["grants"][0]["state"] == "retired"
    assert sum(row["count"] for row in api.status()["daily_counts"]) == 1


def test_closed_bead_without_proof_releases_reservation_and_retires_grant(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    task = _open_task()
    patch_project(monkeypatch, gate_home, [])
    _grant()
    _fresh_report()
    _admission_stubs.issues.append(task)

    with override_flags(approved_launch=True):
        first = _run(gate_home)

    assert first.counters.get("admitted") == 1
    assert api.reservation(_PROJECT, "req-1")["state"] == "submitted"

    task.status = Status.CLOSED
    dry_run_input = admission.collect_dry_run_input([(_PROJECT, Path("/unused"))])
    assert dry_run_input["launch_proofs"] == [
        {
            "project": _PROJECT,
            "bead_id": _BEAD,
            "live_agent_named_bead": False,
            "done_marker_exists": False,
        }
    ]

    with override_flags(approved_launch=True):
        result = _run(gate_home)

    assert len(_admission_stubs.submitted) == 1
    assert result.counters.get("admission_retired") == 1
    assert api.reservation(_PROJECT, "req-1")["state"] == "released"
    (grant,) = api.status()["grants"]
    assert grant["state"] == "retired"
    assert sum(row["count"] for row in api.status()["daily_counts"]) == 1

    with override_flags(approved_launch=True):
        rerun = _run(gate_home)

    assert "admission_retired" not in rerun.counters
    assert api.reservation(_PROJECT, "req-1")["state"] == "released"
    assert api.status()["grants"][0]["state"] == "retired"


def test_closed_bead_with_live_worker_marks_launched(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    task = _open_task()
    patch_project(monkeypatch, gate_home, [])
    _grant()
    _fresh_report()
    _admission_stubs.issues.append(task)

    with override_flags(approved_launch=True):
        _run(gate_home)

    task.status = Status.CLOSED
    _admission_stubs.records.append(_record())
    with override_flags(approved_launch=True):
        result = _run(gate_home)

    assert len(_admission_stubs.submitted) == 1
    assert result.counters.get("admission_retired") == 1
    assert api.reservation(_PROJECT, "req-1")["state"] == "launched"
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
    task = _open_task()
    patch_project(monkeypatch, gate_home, [])
    _grant()
    _fresh_report()
    _admission_stubs.issues.append(task)

    def _lost_ack(_project: str, _request_id: str, _proc: str, _now: int) -> None:
        raise RuntimeError("ack lost")

    monkeypatch.setattr(admission, "_mark_submitted", _lost_ack)
    with override_flags(approved_launch=True):
        _run(gate_home)

    assert len(_admission_stubs.submitted) == 1
    assert api.reservation(_PROJECT, "req-1")["state"] == "reserved"
    assert sum(row["count"] for row in api.status()["daily_counts"]) == 1

    with override_flags(approved_launch=True):
        held = _run(gate_home)

    assert len(_admission_stubs.submitted) == 1
    assert held.counters.get("admission_held") == 1
    assert api.reservation(_PROJECT, "req-1")["state"] == "reserved"

    task.status = final_status
    with override_flags(approved_launch=True):
        settled = _run(gate_home)

    assert len(_admission_stubs.submitted) == 1
    assert settled.counters.get("admission_retired") == 1
    assert api.reservation(_PROJECT, "req-1")["state"] == expected_reservation
    assert api.status()["grants"][0]["state"] == "retired"
    assert sum(row["count"] for row in api.status()["daily_counts"]) == 1


def test_blocked_submit_releases_instead_of_wedging(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    from sase.bead.task_launch import TaskLaunchBlocked

    _admission_stubs.issues.append(_open_task())
    patch_project(monkeypatch, gate_home, [])
    _grant()
    _fresh_report()

    def _blocked(
        _project: str, _bead_id: str, _before_submit: Callable[[str], None]
    ) -> Any:
        raise TaskLaunchBlocked(_bead_id, ["sase-task.9"])

    monkeypatch.setattr(admission, "_submit_task_launch", _blocked)
    with override_flags(approved_launch=True):
        result = _run(gate_home)

    assert _admission_stubs.submitted == []
    assert api.reservation(_PROJECT, "req-1")["state"] == "released"
    assert result.counters.get("admission_retired") == 1

    with override_flags(approved_launch=True):
        result = _run(gate_home)

    assert result.counters.get("admission_retired") is None
    (grant,) = api.status()["grants"]
    assert grant["state"] == "retired"
