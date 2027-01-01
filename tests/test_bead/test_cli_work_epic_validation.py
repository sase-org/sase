"""Validation and locking tests for epic ``sase bead work``."""

from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import shlex

import pytest

from sase.bead import cli as bead_cli
from sase.bead._cli_work_handler_shared import resume_command
from sase.bead.model import BeadTier, IssueType, Status
from sase.bead.project import BeadProject
from sase.main.parser import create_parser

from .cli_work_helpers import make_args, seed_patch_epic, seed_diamond, seed_task

pytestmark = pytest.mark.usefixtures("fake_cli_work_macros")


def test_work_patch_epic_errors_without_project_context(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    epic_id, phase_ids = seed_patch_epic(project_dir)
    monkeypatch.setattr(
        "sase.bead.project_name.infer_project_name_from_cwd",
        lambda: None,
    )

    with pytest.raises(SystemExit) as excinfo:
        bead_cli.handle_bead_work(make_args(epic_id, dry_run=True, yes=True))

    assert excinfo.value.code == 1
    assert "unable to infer the current SASE project" in capsys.readouterr().err
    with BeadProject(project_dir) as proj:
        assert proj.show(epic_id).is_ready_to_work is False
        for pid in phase_ids:
            assert proj.show(pid).status == Status.OPEN


def test_work_rejects_non_plan_bead(
    project_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, phase_ids = seed_diamond(project_dir)

    with pytest.raises(SystemExit) as excinfo:
        bead_cli.handle_bead_work(make_args(phase_ids[0], yes=True))
    assert excinfo.value.code == 1
    assert "only applies to epic plan, task, or flag beads" in capsys.readouterr().err


def test_work_accepts_flag_bead(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from sase.bead.work import VCSLaunchContext

    monkeypatch.setattr(
        "sase.bead._cli_work_task_prompt.resolve_task_vcs_launch_context",
        lambda: VCSLaunchContext(vcs_workflow="git", project_name="sase"),
    )
    with BeadProject(project_dir) as proj:
        flag = proj.create(
            "Remove the demo flag",
            IssueType.TASK,
            size="small",
            task_type="flag",
            task_type_fields={
                "key": "demo_flag",
                "kind": "beta",
                "when_enabled": "new path",
                "when_disabled": "old path",
                "remove_when": "when proven",
                "remove_by_date": "2026-08-01",
                "remove_by_release": "0.1.0",
            },
        )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        lambda *_args, **_kwargs: pytest.fail("dry-run must not checkpoint"),
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents",
        lambda *_args, **_kwargs: pytest.fail("dry-run must not launch"),
    )

    bead_cli.handle_bead_work(make_args(flag.id, dry_run=True))

    assert "only applies to epic plan" not in capsys.readouterr().err


@pytest.mark.parametrize(
    ("option", "value"), [("weight", 1), ("capacity", 1), ("capacity", "0.6x")]
)
def test_work_rejects_queue_override_on_standalone_task_json(
    option: str,
    value: int | str,
    project_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id = seed_task(project_dir)

    with pytest.raises(SystemExit) as excinfo:
        bead_cli.handle_bead_work(
            make_args(task_id, json_output=True, **{option: value})
        )

    assert excinfo.value.code == 1
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["ok"] is False
    assert payload["mode"] == "bead_id"
    assert payload["epic_id"] == task_id
    assert "task bead" in payload["error"]
    assert f"--{option} only applies to epic plan bead" in payload["error"]


def test_capacity_error_after_prior_multi_target_success_keeps_json_lines(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    epic_id, _phase_ids = seed_diamond(project_dir)
    task_id = seed_task(project_dir)
    launches: list[tuple[str, int | None]] = []

    def launch(_project: BeadProject, active_epic_id: str, **kwargs: object) -> bool:
        launches.append((active_epic_id, kwargs["capacity"]))
        return True

    monkeypatch.setattr(
        "sase.bead.cli_work_handler.launch_epic_bead_work",
        launch,
    )

    with pytest.raises(SystemExit) as excinfo:
        bead_cli.handle_bead_work(
            make_args([epic_id, task_id], json_output=True, capacity=2)
        )

    assert excinfo.value.code == 1
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines[0]["ok"] is True
    assert lines[0]["epic_id"] == epic_id
    assert lines[0]["capacity"] == 2
    assert lines[1]["ok"] is False
    assert lines[1]["epic_id"] == task_id
    assert "task bead" in lines[1]["error"]
    assert launches == [(epic_id, 2)]


def test_work_missing_bead_json_error_is_one_envelope(
    project_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        bead_cli.handle_bead_work(make_args("sase-missing", json_output=True))

    assert excinfo.value.code == 1
    captured = capsys.readouterr()
    assert captured.err == ""
    assert json.loads(captured.out) == {
        "ok": False,
        "mode": "bead_id",
        "epic_id": "sase-missing",
        "error": "issue not found: sase-missing",
    }


def test_work_non_plan_bead_json_error_is_one_envelope(
    project_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, phase_ids = seed_diamond(project_dir)

    with pytest.raises(SystemExit) as excinfo:
        bead_cli.handle_bead_work(make_args(phase_ids[0], json_output=True))

    assert excinfo.value.code == 1
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["ok"] is False
    assert payload["mode"] == "bead_id"
    assert payload["epic_id"] == phase_ids[0]
    assert payload["error"].startswith(
        "sase bead work only applies to epic plan, task, or flag beads"
    )


def test_work_rejects_plain_plan_tier(
    project_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with BeadProject(project_dir) as proj:
        plan = proj.create("Plain plan", IssueType.PLAN, tier=BeadTier.PLAN)

    with pytest.raises(SystemExit) as excinfo:
        bead_cli.handle_bead_work(make_args(plan.id, yes=True))
    assert excinfo.value.code == 1
    assert "only applies to epic plan beads" in capsys.readouterr().err


def test_work_plain_plan_tier_json_error_is_one_envelope(
    project_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with BeadProject(project_dir) as proj:
        plan = proj.create("Plain plan", IssueType.PLAN, tier=BeadTier.PLAN)

    with pytest.raises(SystemExit) as excinfo:
        bead_cli.handle_bead_work(make_args(plan.id, json_output=True))

    assert excinfo.value.code == 1
    captured = capsys.readouterr()
    assert captured.err == ""
    assert json.loads(captured.out) == {
        "ok": False,
        "mode": "bead_id",
        "epic_id": plan.id,
        "error": (
            f"sase bead work only applies to epic plan beads (got plan for {plan.id})"
        ),
    }


def test_bead_id_launch_uses_epic_lock_and_reports_only_phase_children(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with BeadProject(project_dir) as proj:
        epic = proj.create("Parent epic", IssueType.PLAN, tier=BeadTier.EPIC)
        phase = proj.create("Real phase", IssueType.PHASE, parent_id=epic.id)
        proj.create(
            "Nested epic",
            IssueType.PLAN,
            parent_id=epic.id,
            tier=BeadTier.EPIC,
        )

    lock_depth = 0
    lock_roots: list[Path] = []

    @contextmanager
    def fake_launch_lock(repo_root: Path):
        nonlocal lock_depth
        lock_roots.append(repo_root)
        lock_depth += 1
        try:
            yield
        finally:
            lock_depth -= 1

    def fake_launch(*_args: object, **_kwargs: object) -> bool:
        assert lock_depth == 1
        return True

    monkeypatch.setattr(
        "sase.bead.cli_work_from_plan_store.epic_plan_launch_lock",
        fake_launch_lock,
    )
    monkeypatch.setattr(
        "sase.bead.cli_work_handler.launch_epic_bead_work",
        fake_launch,
    )

    bead_cli.handle_bead_work(make_args(epic.id, json_output=True))

    payload = json.loads(capsys.readouterr().out)
    assert payload["phase_bead_ids"] == [phase.id]
    assert lock_roots == [project_dir]


@pytest.mark.parametrize(
    ("raw", "text"), [("0.6x", "0.6x"), (".6x", "0.6x"), ("3", "3")]
)
def test_capacity_option_parses_units_and_multipliers(raw: str, text: str) -> None:
    args = create_parser().parse_args(["bead", "work", "sase-64", "-c", raw])

    assert str(args.capacity) == text
    resumed = shlex.split(resume_command("sase-64", capacity=args.capacity))
    assert create_parser().parse_args(resumed[1:]).capacity == args.capacity


@pytest.mark.parametrize("raw", ["1.5", "150%", "0x"])
def test_a_bad_capacity_exits_2_before_the_code_swap_lock(
    raw: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as parsed:
        create_parser().parse_args(["bead", "work", "sase-64", "-c", raw])
    assert parsed.value.code == 2
    assert "<M>x" in capsys.readouterr().err

    def locked(**_kwargs: object) -> None:
        raise AssertionError("the code-swap lock was taken")

    monkeypatch.setattr("sase.dev_update.code_swap_lock.code_swap_reader_lock", locked)
    with pytest.raises(SystemExit) as handled:
        bead_cli.handle_bead_work(make_args("sase-64", capacity=raw))
    assert handled.value.code == 2
