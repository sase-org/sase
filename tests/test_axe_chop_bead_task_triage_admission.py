"""Approved-launch admission through the bead_task_triage tick.

The flag off leaves the tick byte-for-byte unchanged. The flag on admits
granted beads end to end with fake submitters and holds each predicate.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import sase.scripts._bead_task_triage_admission as admission
from sase.bead import approved_launch as api
from sase.bead.model import Dependency, Status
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


def _reasons() -> list[dict[str, Any]]:
    stores = [(PROJECT, Path("/nonexistent"))]
    evaluation_input = admission.collect_dry_run_input(stores)
    return api.evaluate(evaluation_input)


def test_flag_off_leaves_tick_unchanged(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    _admission_stubs.issues.append(open_task())
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    fresh_report()

    result = run_tick(gate_home)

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
    _admission_stubs.issues.append(open_task())
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    fresh_report()

    with override_flags(approved_launch=True):
        result = run_tick(gate_home)

    assert result.counters.get("admitted") == 1
    assert _admission_stubs.submitted == [(PROJECT, BEAD)]
    reservation = api.reservation(PROJECT, "req-1")
    assert reservation is not None
    assert reservation["state"] == "submitted"
    assert reservation["proc_id"] == "proc-1"

    with override_flags(approved_launch=True):
        rerun = run_tick(gate_home)

    assert _admission_stubs.submitted == [(PROJECT, BEAD)]
    assert rerun.counters.get("admission_held") == 1
    assert api.reservation(PROJECT, "req-1")["state"] == "submitted"


def test_admit_counts_reason_per_grant(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    _admission_stubs.issues.append(open_task())
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    fresh_report()

    with override_flags(approved_launch=True):
        decisions = _reasons()
        result = run_tick(gate_home)

    assert decisions[0]["reason_text"] == "approved launch"
    assert result.counters.get("admitted") == 1


def test_blocked_bead_holds_waiting_on_blocker(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    blocked = open_task()
    blocked.dependencies = [
        Dependency(
            issue_id=BEAD,
            depends_on_id="sase-task.2",
            created_at="2026-01-01T00:00:00Z",
        )
    ]
    other = open_task("sase-task.2")
    _admission_stubs.issues.extend([blocked, other])
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    fresh_report()

    with override_flags(approved_launch=True):
        result = run_tick(gate_home)
        decisions = _reasons()

    assert result.counters.get("admission_held") == 1
    assert _admission_stubs.submitted == []
    assert decisions[0]["reason_text"] == "waiting on sase-task.2"


def test_closed_bead_retires_grant(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    task = open_task()
    task.status = Status.CLOSED
    _admission_stubs.issues.append(task)
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    fresh_report()

    with override_flags(approved_launch=True):
        result = run_tick(gate_home)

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
    _admission_stubs.issues.append(open_task())
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    api.revoke(PROJECT, "req-1")
    fresh_report()

    with override_flags(approved_launch=True):
        result = run_tick(gate_home)

    assert _admission_stubs.submitted == []
    assert "admitted" not in result.counters


def test_paused_admission_holds(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    _admission_stubs.issues.append(open_task())
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    fresh_report()
    api.pause("drill")

    with override_flags(approved_launch=True):
        result = run_tick(gate_home)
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
    _admission_stubs.issues.append(open_task())
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    fresh_report(**report)

    with override_flags(approved_launch=True):
        result = run_tick(gate_home)
        decisions = _reasons()

    assert result.counters.get("admission_held") == 1
    assert _admission_stubs.submitted == []
    assert decisions[0]["reason_text"] == reason


def test_stale_report_holds_source_unknown(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    _admission_stubs.issues.append(open_task())
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    api.report_source(
        "bob-tag",
        intake="on",
        unreviewed=0,
        observed_at=api.current_time_unix() - 3600,
    )

    with override_flags(approved_launch=True):
        result = run_tick(gate_home)
        decisions = _reasons()

    assert result.counters.get("admission_held") == 1
    assert _admission_stubs.submitted == []
    assert decisions[0]["reason_text"] == "source unknown"


def test_missing_report_holds_source_unknown(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    _admission_stubs.issues.append(open_task())
    patch_project(monkeypatch, gate_home, [])
    add_grant()

    with override_flags(approved_launch=True):
        result = run_tick(gate_home)

    assert result.counters.get("admission_held") == 1
    assert _admission_stubs.submitted == []


def test_daily_cap_holds(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    import sase.bead.config as bead_config

    _admission_stubs.issues.append(open_task())
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    fresh_report()
    monkeypatch.setattr(bead_config, "get_approved_launch_daily_cap", lambda: 0)

    with override_flags(approved_launch=True):
        result = run_tick(gate_home)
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

    _admission_stubs.issues.append(open_task())
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    fresh_report()
    monkeypatch.setattr(bead_config, "get_approved_launch_tick_cap", lambda: 0)

    with override_flags(approved_launch=True):
        result = run_tick(gate_home)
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

    _admission_stubs.issues.extend([open_task(), open_task("sase-task.2")])
    patch_project(monkeypatch, gate_home, [])
    add_grant()
    add_grant(bead_id="sase-task.2", request_id="req-2")
    fresh_report()
    monkeypatch.setattr(bead_config, "get_approved_launch_tick_cap", lambda: 1)

    with override_flags(approved_launch=True):
        result = run_tick(gate_home)

    # The first evaluation admits grant 1; the re-evaluation with the pass
    # at cap defers both (core checks the tick cap before reservations).
    assert result.counters.get("admitted") == 1
    assert result.counters.get("admission_deferred") == 2
    assert len(_admission_stubs.submitted) == 1
