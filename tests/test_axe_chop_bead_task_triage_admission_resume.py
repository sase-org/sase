"""An interrupted approved launch resumes only when no submit was attempted."""

from __future__ import annotations

import multiprocessing
import os
import signal
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any, NoReturn

import pytest

import sase.scripts._bead_task_triage_admission as admission
import sase.scripts.sase_chop_approved_launch_admission as admission_job
from sase.bead import approved_launch as api
from sase.bead import task_launch
from sase.feature_flags.snapshot import override_flags
from sase.procs import read_procs, submission
from sase.running_field import get_claimed_workspaces
from sase.scripts._bead_gate_projects import ProjectInventory
from sase.workspace_provider import lease
from sase.workspace_provider.ownership import (
    AccessKind,
    MutationOrigin,
    OperationContext,
)
from tests._axe_chop_bead_task_triage_admission_helpers import (
    BEAD,
    PROJECT,
    add_grant,
    admission_stubs_fixture,  # noqa: F401 (registers the admission fixture)
    fresh_report,
    open_task,
    run_tick,
)
from tests._axe_chop_bead_task_triage_helpers import make_runtime, patch_project

type _BeforeSubmit = Callable[[str], None]


def _pass(gate_home: Path) -> dict[str, int]:
    with override_flags(approved_launch=True):
        return admission.run_approved_launch_admission(
            make_runtime(gate_home), inventory_stores=[(PROJECT, gate_home)]
        )


def _decision(gate_home: Path) -> dict[str, Any]:
    (decision,) = api.evaluate(admission.collect_dry_run_input([(PROJECT, gate_home)]))
    return decision


def _reservation(request_id: str = "req-1") -> dict[str, Any]:
    reservation = api.reservation(PROJECT, request_id)
    assert reservation is not None
    return reservation


def _daily_debits() -> int:
    return sum(row["count"] for row in api.status()["daily_counts"])


def _interrupted_launch(stubs: Any, *, age: int = 60) -> None:
    """Leave the journal as a kill during checkout preparation leaves it."""
    stubs.issues.append(open_task())
    add_grant()
    fresh_report()
    admission._reserve(PROJECT, "req-1", BEAD, api.current_time_unix() - age)


def _use_real_submit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Submit through real claims and proc rows, without a remote or supervisor."""
    checkout = tmp_path / "leased"
    checkout.mkdir()
    project_file = tmp_path / f"{PROJECT}.sase"
    project_file.write_text(
        f"WORKSPACE_DIR: {tmp_path}\n\nNAME: {PROJECT}\nSTATUS: Ready\n",
        encoding="utf-8",
    )

    def _context(
        project: str, workspace_num: int, **_kwargs: object
    ) -> OperationContext:
        return OperationContext(
            project=project,
            access_kind=AccessKind.LEASED_OPERATIONAL,
            mutation_origin=MutationOrigin.MACHINE,
            workspace_num=workspace_num,
            checkout_dir=checkout,
            primary_checkout_dir=tmp_path,
            claim_pid=os.getpid(),
            claim_workflow="task-launch",
        )

    monkeypatch.setattr(task_launch, "_task_launch_blockers", lambda *_: [])
    monkeypatch.setattr(lease, "_resolve_project_file", lambda *_: project_file)
    monkeypatch.setattr(
        lease, "_materialize_leased_checkout", lambda *_, **__: checkout
    )
    monkeypatch.setattr(lease, "_prepare_from_primary_remote", lambda *_, **__: None)
    monkeypatch.setattr(lease, "leased_operational_context", _context)
    monkeypatch.setattr(submission, "_launch_reserved", lambda proc, **_: proc)
    monkeypatch.setattr(
        admission,
        "_submit_task_launch",
        lambda project, bead_id, before_submit: (
            task_launch.submit_task_launch_for_project(
                project, bead_id, before_submit=before_submit
            )
        ),
    )
    return project_file


def _sigkill_self(*_args: object, **_kwargs: object) -> NoReturn:
    os.kill(os.getpid(), signal.SIGKILL)
    raise AssertionError("unreachable")


def _run_killed_pass(gate_home: Path, kill_at: str) -> None:
    """Run one pass in a child that dies by SIGKILL when it reaches *kill_at*."""

    def _child() -> None:
        setattr(lease, kill_at, _sigkill_self)
        _pass(gate_home)

    process = multiprocessing.get_context("fork").Process(target=_child)
    process.start()
    process.join(timeout=30)
    if process.is_alive():
        process.kill()
        process.join(timeout=5)
        pytest.fail(f"the pass never reached {kill_at}")
    assert process.exitcode == -signal.SIGKILL


@pytest.mark.parametrize("finisher", ["job", "triage"])
def test_kill_during_lease_preparation_ends_with_one_proc(
    finisher: str,
    gate_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    _admission_stubs.issues.append(open_task())
    add_grant()
    fresh_report()
    project_file = _use_real_submit(monkeypatch, tmp_path)

    _run_killed_pass(gate_home, "_prepare_from_primary_remote")

    # The dead job left its lease claim behind and submitted nothing.
    assert len(get_claimed_workspaces(str(project_file))) == 1
    assert read_procs() == []
    assert _reservation()["submit_phase"] == "preparing"
    assert _decision(gate_home)["reason_code"] == "submit_resumable"

    # Either job finishes what the killed pass began.
    patch_project(monkeypatch, gate_home, [])
    monkeypatch.setattr(
        admission_job,
        "enabled_project_stores",
        lambda *_, **__: ProjectInventory(stores=((PROJECT, gate_home),)),
    )
    with override_flags(approved_launch=True):
        finished = (
            run_tick(gate_home)
            if finisher == "triage"
            else admission_job._run(make_runtime(gate_home))
        )
    assert finished.counters["admitted"] == 1
    assert "admitted" not in _pass(gate_home)

    (proc,) = read_procs()
    assert task_launch.is_task_launch_proc(proc, project=PROJECT, bead_id=BEAD)
    reservation = _reservation()
    assert reservation["state"] == "submitted"
    assert reservation["proc_id"] == proc.proc_id
    assert _daily_debits() == 1


def test_kill_just_after_the_marker_never_submits_again(
    gate_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _admission_stubs,
) -> None:
    _admission_stubs.issues.append(open_task())
    add_grant()
    fresh_report()
    _use_real_submit(monkeypatch, tmp_path)

    _run_killed_pass(gate_home, "submit_via_lease")

    interrupted = _reservation()
    assert interrupted["state"] == "reserved"
    assert interrupted["submit_phase"] == "submitting"
    assert interrupted["proc_id"]

    assert _pass(gate_home) == {"admission_held": 1}
    assert _decision(gate_home)["reason_code"] == "launch_unproven"
    assert read_procs() == []
    assert _reservation() == interrupted
    assert _daily_debits() == 1


def test_resume_logs_one_line(
    gate_home: Path, monkeypatch: pytest.MonkeyPatch, _admission_stubs
) -> None:
    _interrupted_launch(_admission_stubs)
    runtime = make_runtime(gate_home)
    messages: list[str] = []
    monkeypatch.setattr(runtime.log, "info", messages.append)

    with override_flags(approved_launch=True):
        admission.run_approved_launch_admission(
            runtime, inventory_stores=[(PROJECT, gate_home)]
        )

    assert messages == [
        f"[bead_task_triage] approved launch resuming {BEAD}: "
        "an earlier pass stopped before submitting it"
    ]
    assert _admission_stubs.submitted == [(PROJECT, BEAD)]


def test_expired_window_holds_unproven(gate_home: Path, _admission_stubs) -> None:
    _interrupted_launch(_admission_stubs, age=901)

    assert _pass(gate_home) == {"admission_held": 1}

    assert _decision(gate_home)["reason_code"] == "launch_unproven"
    assert _admission_stubs.submitted == []
    assert _reservation()["state"] == "reserved"


def test_legacy_reservation_without_a_phase_holds_unproven(
    gate_home: Path, _admission_stubs
) -> None:
    _interrupted_launch(_admission_stubs)
    connection = sqlite3.connect(api.approved_launch_journal_path())
    with connection:
        connection.execute("UPDATE reservations SET submit_phase = NULL")
    connection.close()

    assert _pass(gate_home) == {"admission_held": 1}

    assert _decision(gate_home)["reason_code"] == "launch_unproven"
    assert _admission_stubs.submitted == []
    assert "submit_phase" not in _reservation()


def test_pause_holds_an_interrupted_launch_until_resumed(
    gate_home: Path, _admission_stubs
) -> None:
    _interrupted_launch(_admission_stubs)
    api.pause("drill")

    assert _pass(gate_home) == {"admission_held": 1}
    assert _decision(gate_home)["reason_code"] == "paused"
    assert _admission_stubs.submitted == []

    api.resume()
    assert _pass(gate_home)["admitted"] == 1
    assert _admission_stubs.submitted == [(PROJECT, BEAD)]


def test_pause_during_preparation_stops_the_submit(
    gate_home: Path, monkeypatch: pytest.MonkeyPatch, _admission_stubs
) -> None:
    _admission_stubs.issues.append(open_task())
    add_grant()
    fresh_report()
    submit = admission._submit_task_launch

    def _paused_meanwhile(
        project: str, bead_id: str, before_submit: _BeforeSubmit
    ) -> Any:
        api.pause("drill")
        return submit(project, bead_id, before_submit)

    with monkeypatch.context() as patch:
        patch.setattr(admission, "_submit_task_launch", _paused_meanwhile)
        assert _pass(gate_home) == {}

    # The real marker refused, so the launch stays resumable.
    assert _admission_stubs.submitted == []
    assert _reservation()["submit_phase"] == "preparing"

    api.resume()
    assert _pass(gate_home)["admitted"] == 1
    assert _admission_stubs.submitted == [(PROJECT, BEAD)]


@pytest.mark.parametrize(
    ("launched", "settled"), [(True, "launched"), (False, "released")]
)
def test_human_resolve_wins_over_resume(
    gate_home: Path, _admission_stubs, launched: bool, settled: str
) -> None:
    _interrupted_launch(_admission_stubs)
    api.resolve(BEAD, launched=launched)

    assert _pass(gate_home) == {"admission_retired": 1}

    assert _admission_stubs.submitted == []
    assert _reservation()["state"] == settled


def test_repeated_lease_error_retries_once_per_pass_without_new_debits(
    gate_home: Path, monkeypatch: pytest.MonkeyPatch, _admission_stubs
) -> None:
    _admission_stubs.issues.extend([open_task(), open_task("sase-task.2")])
    add_grant()
    add_grant("sase-task.2", "req-2")
    fresh_report()
    attempts: list[str] = []

    def _no_lease(_project: str, bead_id: str, _before_submit: _BeforeSubmit) -> Any:
        attempts.append(bead_id)
        raise RuntimeError("no workspace could be prepared")

    with monkeypatch.context() as patch:
        patch.setattr(admission, "_submit_task_launch", _no_lease)
        for expected in (1, 2, 3):
            assert _pass(gate_home) == {}
            assert attempts == [BEAD] * expected
            assert _reservation()["submit_phase"] == "preparing"
            assert _daily_debits() == 1
        # A failed lease ends the pass before it reserves another grant.
        assert api.reservation(PROJECT, "req-2") is None

    assert _pass(gate_home)["admitted"] == 2
    assert _admission_stubs.submitted == [(PROJECT, BEAD), (PROJECT, "sase-task.2")]
    assert _daily_debits() == 2
