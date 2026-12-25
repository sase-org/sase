"""The approved_launch_admission job, and the lock it shares with TaskTriage."""

from __future__ import annotations

import fcntl
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import sase.scripts._bead_task_triage_admission as admission
import sase.scripts._bead_task_triage_reconcile as task_triage
import sase.scripts.sase_chop_approved_launch_admission as job
from sase.axe.state import lumberjack_state_dir
from sase.bead import approved_launch as api
from sase.chops.builtin import BuiltinChopRuntime
from sase.core.paths import sase_home
from sase.feature_flags.snapshot import override_flags
from sase.scripts._bead_gate_projects import ProjectInventory
from tests._axe_chop_bead_task_triage_admission_helpers import (
    BEAD,
    PROJECT,
    add_grant,
    admission_stubs_fixture,  # noqa: F401 (registers the admission fixture)
    fresh_report,
    open_task,
)
from tests._axe_chop_bead_task_triage_helpers import make_runtime, patch_project

_OLDER_TRIAGE_LOCK = "bead_task_triage.lock"


@pytest.fixture(name="listed", autouse=True)
def _listed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """Give the job one project, and record every time it lists them."""
    listed: list[str] = []

    def _stores(_log: Any, *, chop: str) -> ProjectInventory:
        listed.append(chop)
        return ProjectInventory(stores=((PROJECT, tmp_path / "beads"),))

    monkeypatch.setattr(job, "enabled_project_stores", _stores)
    return listed


@pytest.fixture
def checks_dir(gate_home: Path) -> Path:
    """The state folder of the routine that runs TaskTriage."""
    path = lumberjack_state_dir("checks")
    path.mkdir(parents=True)
    return path


def _runtime(tmp_path: Path, *, dry_run: bool = False) -> BuiltinChopRuntime:
    return replace(make_runtime(tmp_path, dry_run=dry_run), name=job.CHOP_NAME)


def _run_job(tmp_path: Path, **kwargs: Any) -> Any:
    with override_flags(approved_launch=True):
        return job._run(_runtime(tmp_path, **kwargs))


def _run_triage(state_dir: Path) -> Any:
    with override_flags(approved_launch=True):
        return task_triage._run(make_runtime(state_dir))


def _grant_open_task(stubs: Any) -> None:
    stubs.issues.append(open_task())
    fresh_report()
    add_grant()


def _doorbell() -> int | None:
    path = sase_home() / "approved_launch.doorbell"
    return path.stat().st_mtime_ns if path.exists() else None


@contextmanager
def _older_triage_runs(state_dir: Path) -> Iterator[None]:
    """Hold the lock the way a TaskTriage from before the shared lock does."""
    with (state_dir / _OLDER_TRIAGE_LOCK).open("a+", encoding="utf-8") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        yield


def test_job_admits_a_granted_task(tmp_path: Path, _admission_stubs) -> None:
    _grant_open_task(_admission_stubs)

    result = _run_job(tmp_path)

    assert result.counters["admitted"] == 1
    assert result.status == "ok"
    assert _admission_stubs.submitted == [(PROJECT, BEAD)]


def test_job_lists_no_projects_without_a_grant(
    tmp_path: Path, listed: list[str], _admission_stubs
) -> None:
    result = _run_job(tmp_path)

    assert (result.status, result.reason) == ("no_op", "nothing_to_admit")
    assert listed == []


def test_job_does_nothing_with_the_flag_off_or_in_a_dry_run(
    tmp_path: Path, listed: list[str], _admission_stubs
) -> None:
    _grant_open_task(_admission_stubs)

    with override_flags(approved_launch=False):
        assert job._run(_runtime(tmp_path)).reason == "nothing_to_admit"
    assert _run_job(tmp_path, dry_run=True).reason == "dry_run"

    assert listed == []
    assert _admission_stubs.submitted == []


def test_unreadable_project_list_admits_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _admission_stubs
) -> None:
    _grant_open_task(_admission_stubs)

    def _broken(*_args: Any, **_kwargs: Any) -> ProjectInventory:
        raise OSError("no projects")

    monkeypatch.setattr(job, "enabled_project_stores", _broken)

    assert _run_job(tmp_path).reason == "nothing_to_admit"
    assert _admission_stubs.submitted == []


def test_log_lines_name_the_job_that_runs_the_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _admission_stubs
) -> None:
    _grant_open_task(_admission_stubs)
    admission._reserve(PROJECT, "req-1", BEAD, api.current_time_unix())
    runtime = _runtime(tmp_path)
    lines: list[str] = []
    monkeypatch.setattr(runtime.log, "info", lines.append)

    with override_flags(approved_launch=True):
        admission.run_approved_launch_admission(
            runtime, inventory_stores=[(PROJECT, tmp_path)]
        )

    assert [line.split(" ", 1)[0] for line in lines] == ["[approved_launch_admission]"]


@pytest.mark.parametrize("first", ["job", "triage"])
def test_two_passes_at_once_submit_one_launch(
    first: str,
    tmp_path: Path,
    checks_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    """The second pass starts while the first one is preparing its launch."""
    patch_project(monkeypatch, checks_dir, [])
    _grant_open_task(_admission_stubs)
    submit = admission._submit_task_launch
    seconds: list[Any] = []

    def _second_pass_meanwhile(project: str, bead_id: str, before_submit: Any) -> Any:
        # Only the first pass is overtaken, also when nothing keeps two apart.
        monkeypatch.setattr(admission, "_submit_task_launch", submit)
        rung = _doorbell()
        if first == "job":
            seconds.append(_run_triage(checks_dir))
            # TaskTriage comes back on its own; it wakes nobody.
            assert _doorbell() == rung
        else:
            seconds.append(_run_job(tmp_path))
            assert _doorbell() != rung
        return submit(project, bead_id, before_submit)

    monkeypatch.setattr(admission, "_submit_task_launch", _second_pass_meanwhile)

    winner = _run_job(tmp_path) if first == "job" else _run_triage(checks_dir)

    assert winner.counters["admitted"] == 1
    (second,) = seconds
    assert not second.counters.get("admitted")
    if first == "triage":
        assert second.reason == "admission_busy"
    assert _admission_stubs.submitted == [(PROJECT, BEAD)]
    assert sum(row["count"] for row in api.status()["daily_counts"]) == 1


def test_job_admits_while_todays_triage_is_still_reconciling(
    tmp_path: Path,
    checks_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    patch_project(monkeypatch, checks_dir, [])
    _grant_open_task(_admission_stubs)
    during: list[Any] = []

    def _gateable(*_args: Any, **_kwargs: Any) -> list[Any]:
        during.append(_run_job(tmp_path))
        return []

    monkeypatch.setattr(task_triage, "_gateable_beads", _gateable)

    _run_triage(checks_dir)

    assert [result.counters["admitted"] for result in during] == [1]
    assert _admission_stubs.submitted == [(PROJECT, BEAD)]


def test_no_pass_runs_beside_a_triage_from_before_an_update(
    tmp_path: Path, checks_dir: Path, _admission_stubs
) -> None:
    _grant_open_task(_admission_stubs)

    with _older_triage_runs(checks_dir):
        rung = _doorbell()
        assert _run_job(tmp_path).reason == "admission_busy"
        assert _doorbell() != rung
    assert _admission_stubs.submitted == []

    assert _run_job(tmp_path).counters["admitted"] == 1
    assert _admission_stubs.submitted == [(PROJECT, BEAD)]


def test_an_older_triage_cannot_start_beside_todays(
    checks_dir: Path, monkeypatch: pytest.MonkeyPatch, _admission_stubs
) -> None:
    patch_project(monkeypatch, checks_dir, [])
    blocked: list[bool] = []

    def _gateable(*_args: Any, **_kwargs: Any) -> list[Any]:
        with (checks_dir / _OLDER_TRIAGE_LOCK).open("a+", encoding="utf-8") as stream:
            with pytest.raises(BlockingIOError):
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        blocked.append(True)
        return []

    monkeypatch.setattr(task_triage, "_gateable_beads", _gateable)

    _run_triage(checks_dir)

    assert blocked == [True]
