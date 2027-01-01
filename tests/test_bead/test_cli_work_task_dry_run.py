"""Standalone task-bead ``sase bead work --dry-run`` tests."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from sase.bead import cli as bead_cli
from sase.bead.model import PhaseSize, Status
from sase.bead.project import BeadProject
from sase.bead.work import VCSLaunchContext
from tests.test_bead.resolution_test_helpers import (
    bead_store_snapshot,
    isolate_bead_store_resolution,
)

from ._cli_work_task_helpers import (
    task_vcs_context,  # noqa: F401 (registers the autouse fixture)
)
from .cli_work_helpers import make_args, seed_task

pytestmark = pytest.mark.usefixtures("fake_cli_work_macros")


def test_task_work_dry_run_is_read_only(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id = seed_task(project_dir)
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        lambda *_args, **_kwargs: pytest.fail("dry-run must not checkpoint"),
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents",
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
        "sase.bead._cli_work_task_prompt.resolve_task_vcs_launch_context",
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
