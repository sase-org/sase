"""An approved launch whose submit may have started is never submitted again."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import sase.scripts._bead_task_triage_admission as admission
from sase.bead import approved_launch as api
from sase.feature_flags.snapshot import override_flags
from tests._axe_chop_bead_task_triage_admission_helpers import (
    BEAD,
    PROJECT,
    add_grant,
    admission_stubs_fixture,  # noqa: F401 (registers the admission fixture)
    fresh_report,
    open_task,
    run_tick,
)
from tests._axe_chop_bead_task_triage_helpers import patch_project


def test_unknown_submit_stops_tick_and_never_retries_reserved_request(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    _admission_stubs.issues.extend([open_task(), open_task("sase-task.2")])
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    add_grant(bead_id="sase-task.2", request_id="req-2")
    fresh_report()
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
        run_tick(gate_home)

    assert _admission_stubs.submitted == [(PROJECT, BEAD)]
    assert api.reservation(PROJECT, "req-1")["state"] == "reserved"
    assert api.reservation(PROJECT, "req-2") is None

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
        run_tick(gate_home)

    assert _admission_stubs.submitted.count((PROJECT, BEAD)) == 1
    assert api.reservation(PROJECT, "req-1")["state"] == "reserved"


def test_lost_submit_reply_consumes_tick_cap(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    import sase.bead.config as bead_config

    _admission_stubs.issues.extend([open_task(), open_task("sase-task.2")])
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    add_grant(bead_id="sase-task.2", request_id="req-2")
    fresh_report()
    monkeypatch.setattr(bead_config, "get_approved_launch_tick_cap", lambda: 1)

    def _record_then_lose_reply(
        project: str, bead_id: str, before_submit: Callable[[str], None]
    ) -> Any:
        before_submit("proc-lost")
        _admission_stubs.submitted.append((project, bead_id))
        raise RuntimeError("reply lost")

    monkeypatch.setattr(admission, "_submit_task_launch", _record_then_lose_reply)
    with override_flags(approved_launch=True):
        run_tick(gate_home)

    assert _admission_stubs.submitted == [(PROJECT, BEAD)]
    assert api.reservation(PROJECT, "req-1")["state"] == "reserved"
    assert api.reservation(PROJECT, "req-2") is None


def test_crash_between_reserve_and_submit_resumes_exactly_once(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    import sase.bead.config as bead_config

    _admission_stubs.issues.append(open_task())
    patch_project(monkeypatch, gate_home, [])
    # The interrupted launch already paid for the only slot of the day.
    monkeypatch.setattr(bead_config, "get_approved_launch_daily_cap", lambda: 1)
    add_grant()
    fresh_report()

    def _boom(
        _project: str, _bead_id: str, _before_submit: Callable[[str], None]
    ) -> Any:
        raise RuntimeError("submitter exploded")

    with monkeypatch.context() as patch, override_flags(approved_launch=True):
        patch.setattr(admission, "_submit_task_launch", _boom)
        crashed = run_tick(gate_home)

    assert _admission_stubs.submitted == []
    reservation = api.reservation(PROJECT, "req-1")
    assert reservation is not None
    assert reservation["state"] == "reserved"
    assert reservation["submit_phase"] == "preparing"
    assert "admitted" not in crashed.counters

    with override_flags(approved_launch=True):
        resumed = run_tick(gate_home)
        rerun = run_tick(gate_home)

    assert _admission_stubs.submitted == [(PROJECT, BEAD)]
    assert resumed.counters.get("admitted") == 1
    assert "admitted" not in rerun.counters
    reservation = api.reservation(PROJECT, "req-1")
    assert reservation is not None
    assert reservation["state"] == "submitted"
    assert reservation["proc_id"] == "proc-1"
    assert sum(row["count"] for row in api.status()["daily_counts"]) == 1


def test_crash_between_submit_and_ack_never_resubmits(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    _admission_stubs.issues.append(open_task())
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    fresh_report()

    calls = {"marks": 0}
    real_mark = admission._mark_submitted

    def _flaky_mark(project: str, request_id: str, proc: str, now: int) -> None:
        calls["marks"] += 1
        if calls["marks"] == 1:
            raise RuntimeError("ack lost")
        real_mark(project, request_id, proc, now)

    monkeypatch.setattr(admission, "_mark_submitted", _flaky_mark)
    with override_flags(approved_launch=True):
        run_tick(gate_home)

    assert len(_admission_stubs.submitted) == 1
    reservation = api.reservation(PROJECT, "req-1")
    assert reservation is not None
    assert reservation["state"] == "reserved"
    assert reservation["submit_phase"] == "submitting"
    assert reservation["proc_id"] == "proc-1"

    with override_flags(approved_launch=True):
        rerun = run_tick(gate_home)

    # The acknowledgement is never retried blindly: the reservation stays
    # reserved until proof (or a human resolve) moves it.
    assert len(_admission_stubs.submitted) == 1
    assert rerun.counters.get("admission_held") == 1
    assert api.reservation(PROJECT, "req-1")["state"] == "reserved"


def test_blocked_submit_releases_instead_of_wedging(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    from sase.bead.task_launch import TaskLaunchBlocked

    _admission_stubs.issues.append(open_task())
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    fresh_report()

    def _blocked(
        _project: str, _bead_id: str, _before_submit: Callable[[str], None]
    ) -> Any:
        raise TaskLaunchBlocked(_bead_id, ["sase-task.9"])

    monkeypatch.setattr(admission, "_submit_task_launch", _blocked)
    with override_flags(approved_launch=True):
        result = run_tick(gate_home)

    assert _admission_stubs.submitted == []
    assert api.reservation(PROJECT, "req-1")["state"] == "released"
    assert result.counters.get("admission_retired") == 1

    with override_flags(approved_launch=True):
        result = run_tick(gate_home)

    assert result.counters.get("admission_retired") is None
    (grant,) = api.status()["grants"]
    assert grant["state"] == "retired"
