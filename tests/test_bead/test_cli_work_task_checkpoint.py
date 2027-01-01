"""Task-bead launch checkpoint and rollback tests for ``sase bead work``."""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest

from sase.bead import cli as bead_cli
from sase.bead.cli_work_commit import (
    TaskLaunchCheckpointError,
    checkpoint_task_work_launch,
)
from sase.bead.model import Status
from sase.bead.project import BeadProject

from ._cli_work_task_helpers import (
    task_vcs_context,  # noqa: F401 (registers the autouse fixture)
)
from .cli_work_helpers import make_args, seed_task, write_bead_agent_meta

pytestmark = pytest.mark.usefixtures("fake_cli_work_macros")


def test_task_checkpoint_commits_and_pushes_before_return(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.bead.sync import _PushOutcome

    task_id = seed_task(project_dir)
    events: list[str] = []

    class Timer:
        def stage(self, *_args: object, **_kwargs: object) -> Any:
            return nullcontext()

    monkeypatch.setattr(
        "sase.bead.sync.commit_task_work_launch",
        lambda *_args, **_kwargs: events.append("commit") or True,
    )
    monkeypatch.setattr(
        "sase.bead.sync.bead_state_is_clean",
        lambda _path: True,
    )
    monkeypatch.setattr(
        "sase.bead.sync.push_bead_work_launch",
        lambda _path, **_kwargs: (
            events.append("push")
            or _PushOutcome(pushed=True, skipped_no_remote=False, error=None)
        ),
    )

    checkpoint_task_work_launch(
        project_dir / "sdd/beads",
        task_id,
        no_push=False,
        timer=Timer(),  # type: ignore[arg-type]
    )

    assert events == ["commit", "push"]


def test_task_checkpoint_reports_contention_timeout_before_no_remote(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.bead.sync import _PushOutcome

    task_id = seed_task(project_dir)
    log_path = project_dir / "sync.log"

    class Timer:
        def stage(self, *_args: object, **_kwargs: object) -> Any:
            return nullcontext()

    monkeypatch.setattr(
        "sase.bead.sync.commit_task_work_launch",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        "sase.bead.sync.bead_state_is_clean",
        lambda _path: True,
    )
    monkeypatch.setattr(
        "sase.bead.cli_work_commit._requires_remote_publication",
        lambda _beads_dir: True,
    )
    monkeypatch.setattr(
        "sase.bead.sync.push_bead_work_launch",
        lambda _path, **_kwargs: _PushOutcome(
            pushed=False,
            skipped_no_remote=False,
            error=None,
            skipped_locked=True,
            log_path=log_path,
        ),
    )

    with pytest.raises(TaskLaunchCheckpointError) as excinfo:
        checkpoint_task_work_launch(
            project_dir / "sdd/beads",
            task_id,
            no_push=False,
            timer=Timer(),  # type: ignore[arg-type]
        )

    message = str(excinfo.value)
    assert "held the store lock" in message
    assert "detached bead store has no push remote" not in message
    assert f"managed sync log: {log_path}" in message


@pytest.mark.parametrize("failure_stage", ["checkpoint", "launch"])
def test_zero_spawn_failure_restores_prior_task_state(
    failure_stage: str,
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
    if failure_stage == "checkpoint":
        monkeypatch.setattr(
            "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                TaskLaunchCheckpointError("commit failed")
            ),
        )
    else:
        monkeypatch.setattr(
            "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
            lambda *_args, **_kwargs: True,
        )
        monkeypatch.setattr(
            "sase.bead._cli_work_task_launch.launch_bead_work_agents",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                RuntimeError("spawn failed")
            ),
        )

    with pytest.raises(SystemExit) as excinfo:
        bead_cli.handle_bead_work(make_args(task_id, yes_to_all=True))

    assert excinfo.value.code == 1
    with BeadProject(project_dir) as project:
        task = project.show(task_id)
        assert (task.status, task.assignee) == (
            Status.IN_PROGRESS,
            "dead-worker",
        )


def test_task_work_rolls_back_moved_task_without_launch(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.bead.cli_work_commit import LaunchCheckpointResult
    from sase.bead.cli_work_task import TaskBeadWorkError, launch_task_bead_work
    from sase.bead.relocation import BeadIdRelocation

    task_id = seed_task(project_dir)
    moved_id = "sase-99"
    rollbacks: list[dict[str, Any]] = []

    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        lambda *_args, **_kwargs: LaunchCheckpointResult(
            True,
            (BeadIdRelocation(task_id, moved_id, "top_level_duplicate"),),
        ),
    )
    monkeypatch.setattr(
        "sase.bead.relocation.resolve_own_bead_id",
        lambda _show, _before, _relocations: moved_id,
    )

    def fake_rollback(
        proj: Any,
        rollback_task_id: str,
        *,
        prior_status: Any,
        prior_assignee: str,
        **_kwargs: Any,
    ) -> None:
        rollbacks.append(
            {
                "task_id": rollback_task_id,
                "prior_status": prior_status,
                "prior_assignee": prior_assignee,
            }
        )

    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.rollback_task_work_launch",
        fake_rollback,
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents",
        lambda *_args, **_kwargs: pytest.fail("relocated task must not launch"),
    )

    with BeadProject(project_dir) as project:
        with pytest.raises(TaskBeadWorkError) as excinfo:
            launch_task_bead_work(
                project,
                task_id,
                dry_run=False,
                yes=True,
                no_push=True,
            )

    assert f"task {task_id} was renumbered to {moved_id}" in str(excinfo.value)
    assert f"sase bead work {moved_id}" in str(excinfo.value)
    assert len(rollbacks) == 1
    assert rollbacks[0]["task_id"] == moved_id
