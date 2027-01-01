"""Tests for CLI dispatch of task beads with a sase_block."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.axe.commit_expectation_stamp import SASE_COMMIT_EXPECTATION_ENV
from sase.bead.cli_work_task import TaskBeadWorkError, launch_task_bead_work
from sase.bead.model import IssueType, PhaseSize, Status
from sase.bead.project import BeadProject
from tests.test_bead.cli_work_helpers import FakeLaunchResult, write_orphan_meta
from tests.test_bead.work_sase_block_helpers import (
    install_pinned_compiler_catalogs,
    vcs as _vcs,
)


@pytest.fixture(autouse=True)
def _pinned_compiler_catalogs(monkeypatch: pytest.MonkeyPatch) -> None:
    install_pinned_compiler_catalogs(monkeypatch)


@pytest.mark.parametrize(
    ("block", "message"),
    [
        ("#bd/work_task: other-99", "conflicts with task"),
        ("#note:: Review this\n%wait:other", "move it before the call"),
        ("{% set v = '%tab:review' %}\n{{ v }}\nWork", "added or removed"),
        ("Work\n{{ '%wait:other' }}", "added or removed"),
        ("$(printf '%%tab:review\\n')\nWork", "added or removed"),
        ("$(printf '%%wait:other\\n')\nWork", "added or removed"),
        ("#three_phase", "missing macro input `target`"),
        ("%{#plan %m:opus | %m:sonnet} Fix.", "`#plan` must cover a whole fork"),
        ("#bd/work_task:other-99\n---\n%wait Review.", "Remove `#bd/work_task`"),
        ("Review.\n---\n%wait #bob", "Remove `#bd/work_task`"),
        ("Draft.\n---\n#note:: Review\n%wait", "would join it"),
        ("$(printf 'Start\\n---\\nextra')\n---\n%wait B", "changed the swarm"),
        ("%if::\n```bash\nexit 1\n```\nFix it.", "%if::"),
        ('%proc(bash="echo hi")', "%proc"),
        ("%proc::\n```bash\necho hi\n```", "%proc"),
    ],
)
def test_cli_refuses_rejected_blocks_before_any_mutation(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    block: str,
    message: str,
) -> None:
    monkeypatch.setenv("SASE_PROMPT_AUTHORSHIP", "human")
    monkeypatch.setattr(
        "sase.bead._cli_work_task_prompt.resolve_task_vcs_launch_context",
        lambda: _vcs("sase"),
    )
    called: list[str] = []
    monkeypatch.setattr(
        "sase.bead.cli_work_task.confirm_cleanup",
        lambda *_a, **_k: called.append("cleanup") or True,
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        lambda *_a, **_k: called.append("checkpoint"),
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents",
        lambda *_a, **_k: called.append("launch") or [FakeLaunchResult()],
    )

    with BeadProject(project_dir) as proj:
        created = proj.create(
            "Bob task",
            IssueType.TASK,
            task_type="bob",
            size=PhaseSize.MEDIUM,
            task_type_fields={"sase_block": block},
        )
        proj.update(created.id, status=Status.READY.value)
        task_id = created.id
    # Seed an orphan meta so any pre-compile cleanup would invoke confirm_cleanup.
    write_orphan_meta(Path.home(), task_id)

    with BeadProject(project_dir) as proj:
        with pytest.raises(TaskBeadWorkError, match=message):
            launch_task_bead_work(proj, task_id, dry_run=False, yes=True, no_push=True)
        assert proj.show(task_id).status is Status.READY
        assert proj.show(task_id).assignee == ""
    assert called == []


def test_cli_allows_static_if_should_run_in_sase_block(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.bead._cli_work_task_prompt.resolve_task_vcs_launch_context",
        lambda: _vcs("sase"),
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        lambda *_a, **_k: None,
    )
    captured: list[str] = []

    def _record_launch(query: str, **_kwargs: object) -> list[FakeLaunchResult]:
        captured.append(query)
        return [FakeLaunchResult()]

    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents",
        _record_launch,
    )

    with BeadProject(project_dir) as proj:
        created = proj.create(
            "Bob task",
            IssueType.TASK,
            task_type="bob",
            size=PhaseSize.SMALL,
            task_type_fields={"sase_block": "%if(should_run=true)\nFix it."},
        )
        proj.update(created.id, status=Status.READY.value)
        task_id = created.id

    with BeadProject(project_dir) as proj:
        launch_task_bead_work(proj, task_id, dry_run=False, yes=True, no_push=True)
    assert len(captured) == 1
    assert "%if(should_run=true)\nFix it." in captured[0]


@pytest.mark.parametrize(
    ("block", "refusal", "shown"),
    [
        (
            "%{%m:opus | %m:sonnet} Fix it.\n---\n%wait\nPick one.",
            None,
            "waits for opus and sonnet, commits, returns the task",
        ),
        ("%id:1 Fix it.\n---\nReview.", "a number as its name", "✗ refused"),
        # Only this local output can say what the block got wrong.
        (
            "Fix it.\n---\n%wait(time=soon) Review.",
            "can't plan the block",
            "Detail: Invalid %wait time= value 'soon'",
        ),
    ],
)
def test_dry_run_shows_the_agents_of_a_swarm_block_and_changes_nothing(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    block: str,
    refusal: str | None,
    shown: str,
) -> None:
    monkeypatch.setattr(
        "sase.bead._cli_work_task_prompt.resolve_task_vcs_launch_context",
        lambda: _vcs("sase"),
    )
    called: list[str] = []
    for module, name in (
        ("cli_work_task", "confirm_cleanup"),
        ("_cli_work_task_launch", "checkpoint_task_work_launch"),
        ("_cli_work_task_launch", "launch_bead_work_agents"),
    ):
        monkeypatch.setattr(
            f"sase.bead.{module}.{name}",
            lambda *_a, _name=name, **_k: called.append(_name),
        )
    with BeadProject(project_dir) as proj:
        task_id = proj.create(
            "Bob task",
            IssueType.TASK,
            task_type="bob",
            size=PhaseSize.SMALL,
            task_type_fields={"sase_block": block},
        ).id
        proj.update(task_id, status=Status.READY.value)
        if refusal is None:
            result = launch_task_bead_work(
                proj, task_id, dry_run=True, yes=True, no_push=True
            )
            assert result.launch_state == "dry_run"
        else:
            with pytest.raises(TaskBeadWorkError) as exc:
                launch_task_bead_work(
                    proj, task_id, dry_run=True, yes=True, no_push=True
                )
            assert exc.value.refusal is not None
            assert exc.value.refusal.kind == "recipe"
            assert refusal in exc.value.refusal.reason
        assert shown in capsys.readouterr().out
        assert proj.show(task_id).status is Status.READY

        if refusal is not None:
            with pytest.raises(TaskBeadWorkError, match=refusal):
                launch_task_bead_work(
                    proj, task_id, dry_run=False, yes=True, no_push=True
                )
    assert called == []


def test_cli_routes_sase_block_refuses_legacy_research_and_no_mutation_on_error(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        "sase.bead._cli_work_task_prompt.resolve_task_vcs_launch_context",
        lambda: _vcs("sase"),
    )

    def _create_bob_task(
        *,
        size: PhaseSize,
        fields: dict[str, str],
        title: str = "Bob task",
    ) -> str:
        with BeadProject(project_dir) as proj:
            created = proj.create(
                title,
                IssueType.TASK,
                task_type="bob",
                size=size,
                task_type_fields=fields,
            )
            proj.update(created.id, status=Status.READY.value)
            return created.id

    # 1. Invalid sase_block refuses BEFORE cleanup, claim, checkpoint, or launch.
    bad_id = _create_bob_task(
        size=PhaseSize.MEDIUM,
        fields={"sase_block": "+owner Disagreeing override"},
    )
    # Seed an orphan meta so any pre-compile cleanup would invoke confirm_cleanup.
    write_orphan_meta(Path.home(), bad_id)

    called = {"cleanup": False, "checkpoint": False, "launch": False}

    def _mark_cleanup(*_args: object, **_kwargs: object) -> bool:
        called["cleanup"] = True
        return True

    def _mark_checkpoint(*_args: object, **_kwargs: object) -> None:
        called["checkpoint"] = True

    def _mark_launch(*_args: object, **_kwargs: object) -> list[FakeLaunchResult]:
        called["launch"] = True
        return [FakeLaunchResult()]

    monkeypatch.setattr("sase.bead.cli_work_task.confirm_cleanup", _mark_cleanup)
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch", _mark_checkpoint
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents", _mark_launch
    )

    with BeadProject(project_dir) as proj:
        with pytest.raises(TaskBeadWorkError):
            launch_task_bead_work(proj, bad_id, dry_run=False, yes=False, no_push=True)
    assert called == {"cleanup": False, "checkpoint": False, "launch": False}

    # 2. Valid sase_block: dry-run matches live launch query and planner env.
    good_id = _create_bob_task(
        size=PhaseSize.LARGE,
        fields={"sase_block": "+sase %m:@xlarge #plan\nImplement {{ bead_id }}"},
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        lambda *_args, **_kwargs: None,
    )
    captured: dict[str, object] = {}

    def _fake_launch(query: str, **kwargs: object) -> list[FakeLaunchResult]:
        captured.clear()
        captured["query"] = query
        captured.update(kwargs)
        return [FakeLaunchResult()]

    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents", _fake_launch
    )

    with BeadProject(project_dir) as proj:
        launch_task_bead_work(proj, good_id, dry_run=True, yes=True, no_push=True)
    dry_out = capsys.readouterr().out
    assert "using @xlarge." in dry_out

    with BeadProject(project_dir) as proj:
        launch_task_bead_work(proj, good_id, dry_run=False, yes=True, no_push=True)
    _ = capsys.readouterr()

    launched_query = captured["query"]
    assert isinstance(launched_query, str)
    assert launched_query.replace(f"%id({good_id},", f"%id(!{good_id},") in dry_out
    assert launched_query.count("#plan") == 1
    assert launched_query.count(f"%id({good_id}, bead={good_id})") == 1
    assert launched_query.count("%id(") == 1
    segment_envs = captured["segment_extra_env"]
    assert isinstance(segment_envs, tuple) and len(segment_envs) == 1
    planner_env = segment_envs[0]
    assert isinstance(planner_env, dict)
    assert planner_env["SASE_BEAD_ID"] == good_id
    assert SASE_COMMIT_EXPECTATION_ENV not in planner_env

    # Non-planner worker MEDIUM task with #commit carries commit expectation stamp.
    worker_id = _create_bob_task(
        size=PhaseSize.MEDIUM,
        fields={"sase_block": "Fix defect #commit"},
    )
    with BeadProject(project_dir) as proj:
        launch_task_bead_work(proj, worker_id, dry_run=False, yes=True, no_push=True)
    _ = capsys.readouterr()
    worker_envs = captured["segment_extra_env"]
    assert isinstance(worker_envs, tuple) and len(worker_envs) == 1
    worker_env = worker_envs[0]
    assert isinstance(worker_env, dict)
    assert worker_env["SASE_BEAD_ID"] == worker_id
    assert SASE_COMMIT_EXPECTATION_ENV in worker_env

    # 3. Absent sase_block with mode=research fails before claim or launch.
    res_id = _create_bob_task(
        size=PhaseSize.MEDIUM,
        fields={"mode": "research"},
    )
    write_orphan_meta(Path.home(), res_id)
    refused = {"cleanup": False, "checkpoint": False, "launch": False}

    def _refused_cleanup(*_args: object, **_kwargs: object) -> bool:
        refused["cleanup"] = True
        return True

    def _refused_checkpoint(*_args: object, **_kwargs: object) -> None:
        refused["checkpoint"] = True

    def _refused_launch(*_args: object, **_kwargs: object) -> list[FakeLaunchResult]:
        refused["launch"] = True
        return [FakeLaunchResult()]

    monkeypatch.setattr("sase.bead.cli_work_task.confirm_cleanup", _refused_cleanup)
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        _refused_checkpoint,
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents", _refused_launch
    )

    with BeadProject(project_dir) as proj:
        with pytest.raises(
            TaskBeadWorkError, match="without a sase_block.*never launches"
        ):
            launch_task_bead_work(proj, res_id, dry_run=True, yes=True, no_push=True)
    with BeadProject(project_dir) as proj:
        assert proj.show(res_id).status is Status.READY
        assert proj.show(res_id).assignee == ""
    assert refused == {"cleanup": False, "checkpoint": False, "launch": False}

    with BeadProject(project_dir) as proj:
        with pytest.raises(TaskBeadWorkError, match="declared swarm.*#research_swarm"):
            launch_task_bead_work(proj, res_id, dry_run=False, yes=True, no_push=True)
    with BeadProject(project_dir) as proj:
        assert proj.show(res_id).status is Status.READY
        assert proj.show(res_id).assignee == ""
    assert refused == {"cleanup": False, "checkpoint": False, "launch": False}
