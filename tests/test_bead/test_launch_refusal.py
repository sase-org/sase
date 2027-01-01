"""A launch that starts no agent says so beside its own proc, and no other does."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sase.bead import approved_launch as api
from sase.bead import cli as bead_cli
from sase.bead import launch_refusal
from sase.bead.cli_work_commit import TaskLaunchCheckpointError
from sase.bead.cli_work_task import TaskBeadWorkError
from sase.bead.launch_refusal import LaunchRefusal, record_launch_refusal
from sase.bead.model import IssueType, PhaseSize
from sase.bead.project import BeadProject
from sase.procs import append_proc, update_proc
from sase.procs.models import Proc
from sase.procs.runtime import proc_runtime_dir
from tests.test_bead.work_sase_block_helpers import install_pinned_compiler_catalogs

from ._cli_work_task_helpers import (
    task_vcs_context,  # noqa: F401 (registers the autouse fixture)
)
from .cli_work_helpers import FakeLaunchResult, make_args, seed_task

pytestmark = pytest.mark.usefixtures("fake_cli_work_macros")

PROC = "proc-1"
PROJECT = "sase"


@pytest.fixture(autouse=True)
def _project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "sase-home"
    home.mkdir()
    monkeypatch.setenv("SASE_HOME", str(home))
    monkeypatch.setattr(
        "sase.bead.project_name.infer_project_name_from_cwd", lambda: PROJECT
    )


def _run_as_proc(monkeypatch: pytest.MonkeyPatch, bead_id: str, **changes: Any) -> None:
    """Make this process the running launch proc of *bead_id*."""
    values: dict[str, Any] = {
        "proc_id": PROC,
        "label": f"Task launch · {bead_id}",
        "kind": "command",
        "status": "running",
        "command": ["sase", "bead", "work", bead_id, "--yes-to-all"],
        "cwd": "/tmp/leased",
        "origin": "api",
        "created_at": "2026-12-19T13:24:41Z",
        "log_path": "/tmp/procs/proc-1.log",
        "project": PROJECT,
        "tags": ["task", "launch"],
        "pgid": os.getpid(),
    }
    append_proc(Proc(**{**values, **changes}))
    monkeypatch.setenv("SASE_PROC_ID", PROC)


def _record() -> dict[str, Any] | None:
    path = proc_runtime_dir(PROC) / "launch-refusal.json"
    return json.loads(path.read_text()) if path.is_file() else None


def _launch(bead_id: str, **kwargs: Any) -> int:
    with pytest.raises(SystemExit) as excinfo:
        bead_cli.handle_bead_work(make_args(bead_id, yes_to_all=True, **kwargs))
    return int(excinfo.value.code or 0)


def _bob_task(project_dir: Path, block: str) -> str:
    with BeadProject(project_dir) as project:
        task = project.create(
            "Bob task",
            IssueType.TASK,
            task_type="bob",
            size=PhaseSize.MEDIUM,
            task_type_fields={"sase_block": block},
        )
        return task.id


def _raise(error: Exception) -> Callable[..., Any]:
    def fail(*_args: object, **_kwargs: object) -> Any:
        raise error

    return fail


def test_a_bad_block_is_a_recipe_refusal_without_private_text(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    install_pinned_compiler_catalogs(monkeypatch)
    bead_id = _bob_task(project_dir, "%m:sonnet #pick_model:opus Fix secret-plan")
    _run_as_proc(monkeypatch, bead_id)

    assert _launch(bead_id) == 1
    assert "multiple_models_in_sase_block" in capsys.readouterr().err
    assert _record() == {
        "project": PROJECT,
        "bead_id": bead_id,
        "proc_id": PROC,
        "kind": "recipe",
        "reason": "the block sets the model twice",
    }
    assert api.launch_refusal(PROJECT, bead_id, PROC) is None  # still running
    update_proc(PROC, status="error", exit_code=1)
    assert api.launch_refusal(PROJECT, bead_id, PROC) == {
        "kind": "recipe",
        "reason": "the block sets the model twice",
    }


@pytest.mark.parametrize(
    ("block", "reason"),
    [
        ("#untrusted_local Fix it", "a local macro is not trusted on this machine"),
        ("Fix it", "no work macro is available on this machine"),
    ],
)
def test_a_setup_error_wrapped_by_the_compiler_is_not_the_blocks_fault(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    block: str,
    reason: str,
) -> None:
    from sase.bead.macros import BeadMacroNotFoundError

    install_pinned_compiler_catalogs(monkeypatch)
    monkeypatch.setattr(
        "sase.bead.macros.resolve_work_task_macro",
        _raise(BeadMacroNotFoundError("missing in /private/path")),
    )
    bead_id = _bob_task(project_dir, block)
    _run_as_proc(monkeypatch, bead_id)

    assert _launch(bead_id) == 1
    record = _record()
    assert record is not None
    assert (record["kind"], record["reason"]) == ("environment", reason)


def test_a_blocker_is_recorded_and_keeps_exit_2(
    project_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bead_id = seed_task(project_dir)
    with BeadProject(project_dir) as project:
        blocker = project.create(
            "Open blocker", IssueType.TASK, task_type="bug", size=PhaseSize.SMALL
        )
        project.add_dependency(bead_id, blocker.id)
    _run_as_proc(monkeypatch, bead_id)

    assert _launch(bead_id) == 2
    record = _record()
    assert record is not None
    assert (record["kind"], record["reason"]) == ("blocked", f"waiting on {blocker.id}")


@pytest.mark.parametrize(
    "error",
    [TaskLaunchCheckpointError("push to git@host failed"), OSError("/private/path")],
)
def test_a_failed_checkpoint_is_an_environment_refusal(
    project_dir: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    bead_id = seed_task(project_dir)
    _run_as_proc(monkeypatch, bead_id)
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch", _raise(error)
    )

    assert _launch(bead_id) == 1
    record = _record()
    assert record is not None
    assert record["kind"] == "environment"
    assert record["reason"] == "could not publish the launch checkpoint"


def _partial_failure() -> Exception:
    error = RuntimeError("second member failed")
    error.results = [FakeLaunchResult()]  # type: ignore[attr-defined]
    return error


@pytest.mark.parametrize(
    "launch",
    [
        _raise(RuntimeError("spawn failed")),
        _raise(_partial_failure()),
        lambda *_a, **_k: [],
        # Even a marked error is not a refusal once agents could start.
        _raise(TaskBeadWorkError("late", refusal=LaunchRefusal("environment", "late"))),
    ],
)
def test_nothing_is_recorded_once_agents_could_start(
    project_dir: Path, monkeypatch: pytest.MonkeyPatch, launch: Callable[..., Any]
) -> None:
    bead_id = seed_task(project_dir)
    _run_as_proc(monkeypatch, bead_id)
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        lambda *_a, **_k: True,
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents", launch
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.rollback_task_work_launch",
        lambda *_a, **_k: None,
    )

    assert _launch(bead_id) == 1
    assert _record() is None


def test_a_requested_run_records_nothing(
    project_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bead_id = seed_task(project_dir)
    _run_as_proc(monkeypatch, bead_id)
    monkeypatch.setattr("sase.bead.cli_work_task.is_run_request", lambda _issue: True)
    monkeypatch.setattr(
        "sase.bead.cli_work_run.launch_requested_run",
        _raise(TaskBeadWorkError("keeps waiting")),
    )

    assert _launch(bead_id) == 1
    assert _record() is None


REFUSAL = LaunchRefusal("environment", "could not claim the bead")


@pytest.mark.parametrize(
    "changes",
    [
        {"pgid": os.getpid() + 1},  # a child inherited the environment
        {"pgid": None},
        {"status": "error"},
        {"project": "other"},
        {"tags": ["launch"]},
        {"command": ["sase", "bead", "work", "sase-t2", "--yes-to-all"]},
        {"command": ["sase", "bead", "work", "sase-t1", "sase-t2", "--yes-to-all"]},
        {"command": ["sase", "bead", "work", "sase-t1", "--dry-run"]},
        {"command": ["sase", "bead", "work", "sase-t1", "--yes-to-all", "--dry-run"]},
    ],
)
def test_only_this_launchs_own_process_may_record(
    monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any]
) -> None:
    _run_as_proc(monkeypatch, "sase-t1", **changes)
    record_launch_refusal(REFUSAL, project=PROJECT, bead_id="sase-t1")
    assert _record() is None


def test_launch_feedback_is_not_read_as_an_option(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    command = ["sase", "bead", "work", "sase-t1", "--yes-to-all"]
    _run_as_proc(
        monkeypatch, "sase-t1", command=[*command, "--launch-feedback", "--dry-run"]
    )
    record_launch_refusal(REFUSAL, project=PROJECT, bead_id="sase-t1")
    assert _record() is not None


def test_no_proc_and_an_unknown_error_record_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _run_as_proc(monkeypatch, "sase-t1")
    record_launch_refusal(None, project=PROJECT, bead_id="sase-t1")
    monkeypatch.delenv("SASE_PROC_ID")
    record_launch_refusal(REFUSAL, project=PROJECT, bead_id="sase-t1")
    assert _record() is None


def test_a_failed_write_keeps_the_output_and_exit(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bead_id = seed_task(project_dir)
    _run_as_proc(monkeypatch, bead_id)
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        _raise(TaskLaunchCheckpointError("commit failed")),
    )
    monkeypatch.setattr(
        "sase.procs.runtime.write_json_atomic", _raise(OSError("disk full"))
    )

    assert _launch(bead_id) == 1
    err = capsys.readouterr().err
    assert "commit failed" in err and "disk full" not in err
    assert _record() is None


def test_the_reason_is_one_bounded_line(monkeypatch: pytest.MonkeyPatch) -> None:
    _run_as_proc(monkeypatch, "sase-t1")
    refusal = LaunchRefusal("environment", "first\nsecond\x1b " + "x" * 400)
    record_launch_refusal(refusal, project=PROJECT, bead_id="sase-t1")
    record = _record()
    assert record is not None
    assert record["reason"].startswith("first second x")
    assert len(record["reason"]) == 300


@pytest.fixture
def _recorded(monkeypatch: pytest.MonkeyPatch) -> Path:
    _run_as_proc(monkeypatch, "sase-t1")
    record_launch_refusal(REFUSAL, project=PROJECT, bead_id="sase-t1")
    update_proc(PROC, status="error", exit_code=1)
    assert api.launch_refusal(PROJECT, "sase-t1", PROC) is not None
    return proc_runtime_dir(PROC) / "launch-refusal.json"


@pytest.mark.parametrize(
    "payload",
    [
        "",
        "not json",
        "[]",
        '{"kind": "environment", "reason": "x"}',
        "other-kind",
        "no-reason",
        "other-proc",
    ],
)
def test_a_malformed_or_foreign_record_is_unknown(
    _recorded: Path, payload: str
) -> None:
    stored = json.loads(_recorded.read_text())
    changes = {
        "other-kind": {"kind": "surprise"},
        "no-reason": {"reason": " \n"},
        "other-proc": {"proc_id": "proc-2"},
    }.get(payload)
    _recorded.write_text(json.dumps({**stored, **changes}) if changes else payload)
    assert api.launch_refusal(PROJECT, "sase-t1", PROC) is None


@pytest.mark.parametrize(
    ("status", "exit_code"), [("success", 0), ("killed", -15), ("running", None)]
)
def test_only_a_failed_proc_can_have_refused(
    monkeypatch: pytest.MonkeyPatch, status: str, exit_code: int | None
) -> None:
    _run_as_proc(monkeypatch, "sase-t1")
    record_launch_refusal(REFUSAL, project=PROJECT, bead_id="sase-t1")
    assert _record() is not None
    update_proc(PROC, status=status, exit_code=exit_code)
    assert api.launch_refusal(PROJECT, "sase-t1", PROC) is None


def test_another_identity_or_an_unreadable_store_is_unknown(
    _recorded: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert api.launch_refusal("other", "sase-t1", PROC) is None
    assert api.launch_refusal(PROJECT, "sase-t2", PROC) is None
    assert api.launch_refusal(PROJECT, "sase-t1", "proc-2") is None
    assert api.launch_refusal(PROJECT, "sase-t1", " ") is None
    monkeypatch.setattr("sase.procs.get_proc", _raise(RuntimeError("locked")))
    assert launch_refusal.read_launch_refusal(PROJECT, "sase-t1", PROC) is None
