"""Blocked task-bead refusal tests for ``sase bead work``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.bead import cli as bead_cli
from sase.bead.model import IssueType, PhaseSize, Status
from sase.bead.project import BeadProject

from ._cli_work_task_helpers import (
    task_vcs_context,  # noqa: F401 (registers the autouse fixture)
)
from .cli_work_helpers import FakeLaunchResult, make_args, seed_task

pytestmark = pytest.mark.usefixtures("fake_cli_work_macros")


def _seed_blocked_task(project_dir: Path) -> tuple[str, str]:
    task_id = seed_task(project_dir)
    with BeadProject(project_dir) as project:
        blocker = project.create(
            "Open blocker", IssueType.TASK, task_type="bug", size=PhaseSize.SMALL
        )
        project.add_dependency(task_id, blocker.id)
        return task_id, blocker.id


def test_blocked_task_is_refused_with_exit_2(
    project_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id, blocker_id = _seed_blocked_task(project_dir)

    with pytest.raises(SystemExit) as excinfo:
        bead_cli.handle_bead_work(make_args(task_id, yes=True))

    assert excinfo.value.code == 2
    err = capsys.readouterr().err
    assert f"{task_id} waits on {blocker_id}" in err
    assert "sase bead dep rm" in err
    with BeadProject(project_dir) as project:
        assert project.show(task_id).status is Status.READY


def test_blocked_task_dry_run_is_refused_with_exit_2(
    project_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id, blocker_id = _seed_blocked_task(project_dir)

    with pytest.raises(SystemExit) as excinfo:
        bead_cli.handle_bead_work(make_args(task_id, dry_run=True))

    assert excinfo.value.code == 2
    assert blocker_id in capsys.readouterr().err


def test_blocked_task_json_reports_teaching_message(
    project_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id, blocker_id = _seed_blocked_task(project_dir)

    with pytest.raises(SystemExit) as excinfo:
        bead_cli.handle_bead_work(make_args(task_id, json_output=True))

    assert excinfo.value.code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["task_id"] == task_id
    assert blocker_id in payload["error"]
    assert "sase bead dep rm" in payload["error"]


def test_task_with_closed_blocker_launches(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id, blocker_id = _seed_blocked_task(project_dir)
    with BeadProject(project_dir) as project:
        project.close([blocker_id])
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents",
        lambda *_args, **_kwargs: [FakeLaunchResult()],
    )

    bead_cli.handle_bead_work(make_args(task_id, yes_to_all=True))
