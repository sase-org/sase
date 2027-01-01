"""Task-bead assignee and stale-agent cleanup tests for ``sase bead work``."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.bead import cli as bead_cli
from sase.bead.model import Status
from sase.bead.project import BeadProject

from ._cli_work_task_helpers import (
    task_vcs_context,  # noqa: F401 (registers the autouse fixture)
)
from .cli_work_helpers import (
    FakeLaunchResult,
    make_args,
    seed_task,
    write_bead_agent_meta,
)

pytestmark = pytest.mark.usefixtures("fake_cli_work_macros")


def test_in_progress_task_with_live_assignee_is_idempotent_success(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id = seed_task(
        project_dir,
        status=Status.IN_PROGRESS,
        assignee="existing-worker",
    )
    fake_home = project_dir / "home"
    fake_home.mkdir()
    write_bead_agent_meta(
        fake_home,
        "existing-worker",
        bead_id=task_id,
    )
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents",
        lambda *_args, **_kwargs: pytest.fail("live task must not relaunch"),
    )

    bead_cli.handle_bead_work(make_args(task_id, yes_to_all=True))

    assert "already assigned to live agent existing-worker" in (capsys.readouterr().out)
    with BeadProject(project_dir) as project:
        task = project.show(task_id)
        assert (task.status, task.assignee) == (
            Status.IN_PROGRESS,
            "existing-worker",
        )


def test_stale_in_progress_task_cleans_up_before_mutation(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id = seed_task(
        project_dir,
        status=Status.IN_PROGRESS,
        assignee="dead-worker",
    )
    fake_home = project_dir / "home"
    fake_home.mkdir()
    write_bead_agent_meta(
        fake_home,
        "dead-worker",
        bead_id=task_id,
        done=True,
        outcome="failed",
    )
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    events: list[str] = []
    from sase.agent.names import AgentNameWipeResult

    def fake_wipe(name: str) -> AgentNameWipeResult:
        events.append("cleanup")
        assert name == "dead-worker"
        return AgentNameWipeResult(
            target_name=name,
            found=True,
            registry_names_removed=(name,),
        )

    monkeypatch.setattr("sase.agent.names.wipe_agent_name_for_reuse", fake_wipe)
    monkeypatch.setattr(
        "sase.bead.cli_work_task.save_missing_before_launch",
        lambda _task_id: events.append("save contributions"),
    )

    def checkpoint(*_args: object, **_kwargs: object) -> bool:
        events.append("checkpoint")
        return True

    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        checkpoint,
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents",
        lambda *_args, **_kwargs: events.append("launch") or [FakeLaunchResult()],
    )

    bead_cli.handle_bead_work(make_args(task_id, yes_to_all=True))

    assert events == ["save contributions", "cleanup", "checkpoint", "launch"]
    with BeadProject(project_dir) as project:
        task = project.show(task_id)
        assert (task.status, task.assignee) == (Status.IN_PROGRESS, task_id)


def test_yes_does_not_skip_destructive_cleanup_confirmation(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id = seed_task(project_dir)
    fake_home = project_dir / "home"
    fake_home.mkdir()
    write_bead_agent_meta(
        fake_home,
        task_id,
        bead_id=task_id,
        waiting=True,
    )
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    monkeypatch.setattr(
        "sase.bead.cli_work_task.confirm_cleanup",
        lambda: False,
    )

    bead_cli.handle_bead_work(make_args(task_id, yes=True))

    with BeadProject(project_dir) as project:
        task = project.show(task_id)
        assert (task.status, task.assignee) == (Status.READY, "")


def test_task_work_refuses_mismatched_bead_owner_without_cleanup(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id = seed_task(project_dir)
    fake_home = project_dir / "home"
    fake_home.mkdir()
    write_bead_agent_meta(fake_home, task_id, bead_id="other-task")
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    monkeypatch.setattr(
        "sase.agent.names.wipe_agent_name_for_reuse",
        lambda name: pytest.fail(f"mismatched owner must not be wiped: {name}"),
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents",
        lambda *_args, **_kwargs: pytest.fail("mismatched owner must not launch"),
    )

    with pytest.raises(SystemExit) as excinfo:
        bead_cli.handle_bead_work(make_args(task_id, yes_to_all=True))

    assert excinfo.value.code == 1
    assert "not associated with expected bead" in capsys.readouterr().err
    with BeadProject(project_dir) as project:
        task = project.show(task_id)
        assert (task.status, task.assignee) == (Status.READY, "")
