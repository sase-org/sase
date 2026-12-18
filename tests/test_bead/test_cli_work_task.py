"""Standalone task-bead ``sase bead work`` lifecycle tests."""

from __future__ import annotations

import json
import shutil
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest

from sase.bead import cli as bead_cli
from sase.axe.commit_expectation_stamp import SASE_COMMIT_EXPECTATION_ENV
from sase.bead.cli_work_commit import (
    TaskLaunchCheckpointError,
    checkpoint_task_work_launch,
)
from sase.bead.model import IssueType, PhaseSize, Status
from sase.bead.project import BeadProject
from sase.bead.work import SASE_BEAD_ID_ENV, VCSLaunchContext
from tests.test_bead.resolution_test_helpers import (
    bead_store_snapshot,
    isolate_bead_store_resolution,
)

from .cli_work_helpers import (
    FakeLaunchResult,
    make_args,
    seed_task,
    write_bead_agent_meta,
)

pytestmark = pytest.mark.usefixtures("fake_cli_work_macros")


@pytest.fixture(autouse=True)
def task_vcs_context(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "sase.bead.cli_work_task.resolve_task_vcs_launch_context",
        lambda: VCSLaunchContext(vcs_workflow="git", project_name="sase"),
    )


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
        "sase.bead.cli_work_task.checkpoint_task_work_launch",
        checkpoint,
    )
    monkeypatch.setattr("sase.bead.cli_work_task.launch_bead_work_agents", launch)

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
        "sase.bead.cli_work_task.checkpoint_task_work_launch",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        "sase.bead.cli_work_task.launch_bead_work_agents",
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
        "sase.bead.cli_work_task.checkpoint_task_work_launch",
        lambda *_args, **_kwargs: True,
    )

    def launch(query: str, **_kwargs: object) -> list[FakeLaunchResult]:
        captured["query"] = query
        captured.update(_kwargs)
        return [FakeLaunchResult()]

    monkeypatch.setattr("sase.bead.cli_work_task.launch_bead_work_agents", launch)

    bead_cli.handle_bead_work(make_args(task_id, yes=True))

    lines = captured["query"].splitlines()
    assert f"#bd/work_task:{task_id}" in lines
    assert ("#plan" in lines) is (size in {PhaseSize.LARGE, PhaseSize.XLARGE})
    [segment_env] = captured["segment_extra_env"]
    assert (SASE_COMMIT_EXPECTATION_ENV in segment_env) is stamped


def test_task_work_dry_run_is_read_only(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id = seed_task(project_dir)
    monkeypatch.setattr(
        "sase.bead.cli_work_task.checkpoint_task_work_launch",
        lambda *_args, **_kwargs: pytest.fail("dry-run must not checkpoint"),
    )
    monkeypatch.setattr(
        "sase.bead.cli_work_task.launch_bead_work_agents",
        lambda *_args, **_kwargs: pytest.fail("dry-run must not launch"),
    )

    bead_cli.handle_bead_work(make_args(task_id, dry_run=True))

    with BeadProject(project_dir) as project:
        task = project.show(task_id)
        assert (task.status, task.assignee) == (Status.READY, "")
    output = capsys.readouterr().out
    assert "--- Task prompt (dry run) ---" in output
    assert f"#bd/work_task:{task_id}" in output


def test_task_work_foreign_full_id_uses_owner_launch_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    owner = tmp_path / "owner"
    caller = tmp_path / "caller"
    caller.mkdir()
    with BeadProject.init(owner):
        pass
    task_id = seed_task(owner)
    isolate_bead_store_resolution(monkeypatch, owner, project_name="owner")
    monkeypatch.chdir(caller)
    monkeypatch.setattr(
        "sase.bead.operation_context.enabled_project_store_snapshots",
        lambda: (bead_store_snapshot("owner", owner, task_id),),
    )
    routed_contexts: list[object] = []

    def resolve_vcs_context(*, bead_context: object | None = None) -> VCSLaunchContext:
        assert bead_context is not None
        routed_contexts.append(bead_context)
        assert getattr(bead_context, "project_key", None) == "owner"
        assert getattr(bead_context, "write_beads_dir", None) == owner / "sdd/beads"
        return VCSLaunchContext(vcs_workflow="git", project_name="owner")

    monkeypatch.setattr(
        "sase.bead.cli_work_task.resolve_task_vcs_launch_context",
        resolve_vcs_context,
    )

    bead_cli.handle_bead_work(make_args(task_id, dry_run=True))

    assert len(routed_contexts) == 1
    output = capsys.readouterr().out
    assert "+owner" in output
    assert f"#bd/work_task:{task_id}" in output


@pytest.mark.parametrize(
    ("size", "alias", "expects_plan"),
    [
        (PhaseSize.XSMALL, "@xsmall", False),
        (PhaseSize.SMALL, "@small", False),
        (PhaseSize.MEDIUM, "@medium", False),
        (PhaseSize.LARGE, "@large", True),
        (PhaseSize.XLARGE, "@xlarge", True),
    ],
)
def test_task_work_dry_run_routes_all_sizes_through_phase_policy(
    size: PhaseSize,
    alias: str,
    expects_plan: bool,
    project_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id = seed_task(project_dir, size=size)

    bead_cli.handle_bead_work(make_args(task_id, dry_run=True))

    prompt = capsys.readouterr().out.split("--- Task prompt (dry run) ---\n", 1)[1]
    assert f"%m:{alias}" in prompt.splitlines()
    assert ("#plan" in prompt.splitlines()) is expects_plan
    assert "\n---\n" not in prompt


def test_task_work_dry_run_normalizes_legacy_sizeless_task_to_small(
    project_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with BeadProject(project_dir) as project:
        issues_path = project.beads_dir / "issues.jsonl"
        events_dir = project.beads_dir / "events"
    legacy = {
        "id": "sase-legacy",
        "title": "Legacy sizeless task",
        "status": "ready",
        "issue_type": "task",
        "parent_id": None,
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
        "dependencies": [],
    }
    issues_path.write_text(json.dumps(legacy) + "\n", encoding="utf-8")
    if events_dir.exists():
        shutil.rmtree(events_dir)

    bead_cli.handle_bead_work(make_args("sase-legacy", dry_run=True))

    prompt = capsys.readouterr().out.split("--- Task prompt (dry run) ---\n", 1)[1]
    assert "%m:@small" in prompt.splitlines()
    assert "#plan" not in prompt.splitlines()


def test_task_work_persists_durable_stage_timing(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id = seed_task(project_dir)
    timing_path = project_dir / "launch_timing.jsonl"
    monkeypatch.setenv("SASE_TUI_LAUNCH_TIMING_PATH", str(timing_path))
    monkeypatch.delenv("SASE_BEAD_WORK_TIMING", raising=False)

    bead_cli.handle_bead_work(make_args(task_id, dry_run=True))

    records = [
        json.loads(line)
        for line in timing_path.read_text(encoding="utf-8").splitlines()
    ]
    record = next(
        record
        for record in records
        if record["operation"] == "bead_work" and record["event"] == "launch_timing"
    )
    stage_records = [
        record for record in records if record["event"] == "launch_timing_stage"
    ]
    stage_names = {stage["stage"] for stage in record["stages"]}
    assert record["operation"] == "bead_work"
    assert record["bead_id"] == task_id
    assert record["correlation_id"]
    assert stage_records
    assert {
        "project_open",
        "initial_show",
        "plan_launch_lock",
        "macro_lookup",
        "vcs_context",
        "prompt_render",
    } <= stage_names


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
        "sase.bead.cli_work_task.launch_bead_work_agents",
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

    def checkpoint(*_args: object, **_kwargs: object) -> bool:
        events.append("checkpoint")
        return True

    monkeypatch.setattr(
        "sase.bead.cli_work_task.checkpoint_task_work_launch",
        checkpoint,
    )
    monkeypatch.setattr(
        "sase.bead.cli_work_task.launch_bead_work_agents",
        lambda *_args, **_kwargs: events.append("launch") or [FakeLaunchResult()],
    )

    bead_cli.handle_bead_work(make_args(task_id, yes_to_all=True))

    assert events == ["cleanup", "checkpoint", "launch"]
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
        "sase.bead.cli_work_task.launch_bead_work_agents",
        lambda *_args, **_kwargs: pytest.fail("mismatched owner must not launch"),
    )

    with pytest.raises(SystemExit) as excinfo:
        bead_cli.handle_bead_work(make_args(task_id, yes_to_all=True))

    assert excinfo.value.code == 1
    assert "not associated with expected bead" in capsys.readouterr().err
    with BeadProject(project_dir) as project:
        task = project.show(task_id)
        assert (task.status, task.assignee) == (Status.READY, "")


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
            "sase.bead.cli_work_task.checkpoint_task_work_launch",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                TaskLaunchCheckpointError("commit failed")
            ),
        )
    else:
        monkeypatch.setattr(
            "sase.bead.cli_work_task.checkpoint_task_work_launch",
            lambda *_args, **_kwargs: True,
        )
        monkeypatch.setattr(
            "sase.bead.cli_work_task.launch_bead_work_agents",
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


def test_task_work_json_reports_task_launch_state(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id = seed_task(project_dir)
    monkeypatch.setattr(
        "sase.bead.cli_work_task.checkpoint_task_work_launch",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        "sase.bead.cli_work_task.launch_bead_work_agents",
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
        "sase.bead.cli_work_task.checkpoint_task_work_launch",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        "sase.bead.cli_work_task.launch_bead_work_agents",
        lambda *_args, **_kwargs: [FakeLaunchResult()],
    )

    bead_cli.handle_bead_work(make_args(task_id, yes_to_all=True))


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
        "sase.bead.cli_work_task.checkpoint_task_work_launch",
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
        "sase.bead.cli_work_task.rollback_task_work_launch",
        fake_rollback,
    )
    monkeypatch.setattr(
        "sase.bead.cli_work_task.launch_bead_work_agents",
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
