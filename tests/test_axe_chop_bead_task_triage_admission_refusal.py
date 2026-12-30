"""A launch that verifiably started no agent settles without a second submit."""

from __future__ import annotations

from collections.abc import Callable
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
    agent_record,
    fresh_report,
    open_task,
    run_tick,
)
from tests._axe_chop_bead_task_triage_helpers import patch_project

type Tick = Callable[[], None]


@pytest.fixture
def refused(
    gate_home: Path, monkeypatch: pytest.MonkeyPatch, _admission_stubs: Any
) -> dict[tuple[str, str, str], dict[str, str]]:
    """Submit one approved launch whose proc then refused it."""
    _admission_stubs.issues.append(open_task())
    patch_project(monkeypatch, gate_home, [])
    records: dict[tuple[str, str, str], dict[str, str]] = {}
    monkeypatch.setattr(
        admission, "launch_refusal", lambda *identity: records.get(identity)
    )
    add_grant()
    fresh_report()
    _tick(gate_home)
    assert _state() == ("admitted", "submitted")
    records[(PROJECT, BEAD, "proc-1")] = {
        "kind": "recipe",
        "reason": "the block sets the model twice",
    }
    return records


def _tick(gate_home: Path) -> None:
    with override_flags(approved_launch=True):
        run_tick(gate_home)


def _state(request_id: str = "req-1") -> tuple[str, str]:
    grant = next(
        row for row in api.status()["grants"] if row["request_id"] == request_id
    )
    reservation = api.reservation(PROJECT, request_id)
    assert reservation is not None
    return grant["state"], reservation["state"]


def _daily() -> int:
    return sum(row["count"] for row in api.status()["daily_counts"])


def test_refusal_releases_then_retires_once(
    gate_home: Path, refused: Any, _admission_stubs: Any
) -> None:
    for _ in range(3):
        _tick(gate_home)
        assert _state() == ("retired", "released")
    assert _admission_stubs.submitted == [(PROJECT, BEAD)]
    assert _daily() == 1


def test_a_new_blocker_or_an_exhausted_cap_does_not_hide_a_refusal(
    gate_home: Path,
    refused: Any,
    _admission_stubs: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = _admission_stubs.issues[0]
    blocker = open_task("sase-blocker.1")
    task.dependencies = [Dependency(BEAD, blocker.id, "2026-12-20T12:00:00Z")]
    _admission_stubs.issues.append(blocker)
    monkeypatch.setattr("sase.bead.config.get_approved_launch_daily_cap", lambda: 1)
    monkeypatch.setattr("sase.bead.config.get_approved_launch_tick_cap", lambda: 0)

    _tick(gate_home)
    assert _state() == ("retired", "released")


def test_a_lost_acknowledgement_settles_too(
    gate_home: Path, monkeypatch: pytest.MonkeyPatch, _admission_stubs: Any
) -> None:
    _admission_stubs.issues.append(open_task())
    patch_project(monkeypatch, gate_home, [])

    def lose_reply(
        _project: str, _bead: str, before_submit: Callable[[str], None]
    ) -> Any:
        before_submit("proc-lost")
        raise RuntimeError("submit reply lost")

    monkeypatch.setattr(admission, "_submit_task_launch", lose_reply)
    add_grant()
    fresh_report()
    _tick(gate_home)
    assert _state() == ("admitted", "reserved")

    monkeypatch.setattr(
        admission,
        "launch_refusal",
        lambda _project, _bead, proc_id: (
            {"kind": "environment", "reason": "x"} if proc_id == "proc-lost" else None
        ),
    )
    _tick(gate_home)
    assert _state() == ("retired", "released")


def test_no_matching_evidence_keeps_the_hold(
    gate_home: Path, refused: dict[Any, Any]
) -> None:
    refused[(PROJECT, BEAD, "proc-2")] = refused.pop((PROJECT, BEAD, "proc-1"))
    _tick(gate_home)
    assert _state() == ("admitted", "submitted")


@pytest.mark.parametrize("proof", ["live", "done", "in_progress"])
def test_every_launch_proof_wins(
    gate_home: Path, refused: Any, _admission_stubs: Any, proof: str
) -> None:
    if proof == "in_progress":
        _admission_stubs.issues[0].status = Status.IN_PROGRESS
    else:
        _admission_stubs.records.append(agent_record(done=proof == "done"))
    _tick(gate_home)
    assert _state() == ("retired", "launched")


def test_a_manual_mark_launched_wins_the_race(
    gate_home: Path, refused: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_release = admission._release

    def launched_first(project: str, request_id: str) -> None:
        admission._mark_launched(project, request_id)
        real_release(project, request_id)

    monkeypatch.setattr(admission, "_release", launched_first)
    _tick(gate_home)
    assert _state() == ("admitted", "launched")  # the release was refused

    _tick(gate_home)
    assert _state() == ("retired", "launched")


def test_a_crash_between_release_and_retire_is_finished_later(
    gate_home: Path,
    refused: Any,
    _admission_stubs: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_retire = admission.retire_grant

    def crash(*_args: object) -> None:
        raise RuntimeError("journal busy")

    monkeypatch.setattr(admission, "retire_grant", crash)
    _tick(gate_home)
    assert _state() == ("admitted", "released")

    monkeypatch.setattr(admission, "retire_grant", real_retire)
    _tick(gate_home)
    assert _state() == ("retired", "released")
    assert _admission_stubs.submitted == [(PROJECT, BEAD)]
    assert _daily() == 1


def test_dry_run_reports_the_refusal_and_changes_nothing(refused: Any) -> None:
    before = api.status()
    evaluation = admission.collect_dry_run_input([(PROJECT, "store")])
    (decision,) = api.evaluate(evaluation)
    assert (decision["verdict"], decision["reason_code"]) == (
        "retire",
        "launch_refused",
    )
    assert api.status() == before
