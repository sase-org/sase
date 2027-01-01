"""Standalone task-bead ``sase bead work`` launch tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase.bead import cli as bead_cli
from sase.axe.commit_expectation_stamp import SASE_COMMIT_EXPECTATION_ENV
from sase.bead.model import PhaseSize, Status
from sase.bead.project import BeadProject
from sase.bead.work import SASE_BEAD_ID_ENV, VCSLaunchContext

from ._cli_work_task_helpers import (
    task_vcs_context,  # noqa: F401 (registers the autouse fixture)
)
from .cli_work_helpers import FakeLaunchResult, make_args, seed_task

pytestmark = pytest.mark.usefixtures("fake_cli_work_macros")


@pytest.mark.parametrize("status", [Status.OPEN, Status.READY])
def test_task_work_launches_one_checkpointed_agent(
    status: Status,
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id = seed_task(project_dir, status=status)
    events: list[str] = []
    captured: dict[str, Any] = {}

    def checkpoint(*_args: object, **_kwargs: object) -> bool:
        with BeadProject(project_dir) as project:
            task = project.show(task_id)
            assert (task.status, task.assignee) == (
                Status.IN_PROGRESS,
                task_id,
            )
        events.append("checkpoint")
        return True

    def launch(
        query: str,
        *,
        segment_extra_env: tuple[dict[str, str], ...],
        expected_names: set[str],
        launch_context: VCSLaunchContext,
    ) -> list[FakeLaunchResult]:
        events.append("launch")
        captured["query"] = query
        captured["env"] = segment_extra_env
        captured["names"] = expected_names
        captured["context"] = launch_context
        return [FakeLaunchResult()]

    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        checkpoint,
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents", launch
    )

    bead_cli.handle_bead_work(
        make_args(
            task_id,
            yes=True,
            launch_feedback="Preserve the public API.",
        )
    )

    assert events == ["checkpoint", "launch"]
    assert captured["query"] == (
        f"+sase\n"
        f"%id({task_id}, bead={task_id})\n"
        f"%m:@small\n"
        f"#bd/work_task:{task_id}\n"
        "Preserve the public API."
    )
    assert captured["env"][0][SASE_BEAD_ID_ENV] == task_id
    assert captured["names"] == {task_id}
    with BeadProject(project_dir) as project:
        task = project.show(task_id)
        assert (task.status, task.assignee) == (Status.IN_PROGRESS, task_id)
    output = capsys.readouterr().out
    assert "Standalone task" in output
    assert f"✓ Launched agent {task_id} for task {task_id}" in output


def test_bob_task_work_redacts_private_title_from_terminal_output(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    private_title = "Privacy Marker Bob Request Title"
    task_id = seed_task(
        project_dir,
        title=private_title,
        task_type="bob",
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents",
        lambda *_args, **_kwargs: [FakeLaunchResult()],
    )

    bead_cli.handle_bead_work(make_args(task_id, yes=True))

    output = capsys.readouterr().out
    assert private_title not in output
    assert output.count("private Bob task") == 2


@pytest.mark.parametrize(
    ("size", "stamped"),
    [
        (PhaseSize.SMALL, True),
        (PhaseSize.LARGE, False),
        (PhaseSize.XLARGE, False),
    ],
)
def test_task_work_launch_query_and_stamp_follow_task_size(
    size: PhaseSize,
    stamped: bool,
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id = seed_task(project_dir, size=size)
    captured: dict[str, Any] = {}

    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        lambda *_args, **_kwargs: True,
    )

    def launch(query: str, **_kwargs: object) -> list[FakeLaunchResult]:
        captured["query"] = query
        captured.update(_kwargs)
        return [FakeLaunchResult()]

    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents", launch
    )

    bead_cli.handle_bead_work(make_args(task_id, yes=True))

    lines = captured["query"].splitlines()
    assert f"#bd/work_task:{task_id}" in lines
    assert ("#plan" in lines) is (size in {PhaseSize.LARGE, PhaseSize.XLARGE})
    [segment_env] = captured["segment_extra_env"]
    assert (SASE_COMMIT_EXPECTATION_ENV in segment_env) is stamped


def test_task_work_json_reports_task_launch_state(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id = seed_task(project_dir)
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents",
        lambda *_args, **_kwargs: [FakeLaunchResult()],
    )

    bead_cli.handle_bead_work(make_args(task_id, json_output=True))

    captured = capsys.readouterr()
    assert captured.err == ""
    assert json.loads(captured.out) == {
        "agent_name": task_id,
        "dry_run": False,
        "launch_state": "launched",
        "launched": True,
        "mode": "bead_id",
        "ok": True,
        "task_id": task_id,
        "workspace_num": 7,
    }


@pytest.mark.parametrize("status", [Status.CLAIMED, Status.CLOSED])
def test_invalid_task_status_is_rejected_without_mutation(
    status: Status,
    project_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id = seed_task(project_dir, status=status)

    with pytest.raises(SystemExit) as excinfo:
        bead_cli.handle_bead_work(make_args(task_id, yes=True))

    assert excinfo.value.code == 1
    assert f"cannot be launched from status={status.value}" in capsys.readouterr().err
