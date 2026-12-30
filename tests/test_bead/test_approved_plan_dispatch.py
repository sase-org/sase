"""Approval hooks submit one lease-independent job only after success."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, call

import pytest

from sase.bead.cli_location import BeadsLocation
from sase.bead.cli_work_from_plan import work_from_plan_file
from sase.bead.model import IssueType
from sase.bead.operation_context import BeadOperationContext
from sase.bead.project import BeadProject
from sase.sdd import approved_plan_links as worker
from sase.sdd.store import SddStore
from tests._plan_approve_render_helpers import make_direct_plan
from tests.plan_validation_helpers import VALID_TALE_PLAN
from tests.sdd_store._helpers import clone
from tests.test_bead.cli_work_from_plan_helpers import (
    epic_plan_with_parent,
    write_plan_update,
)
from tests.test_plan_approval_archive_project_resolution import ARCHIVE_SURFACES
from tests.test_plan_archive_approval_recovery import (
    _archive_harness,
    _seed_plans_origin,
)


@pytest.fixture
def launch(monkeypatch: pytest.MonkeyPatch) -> Mock:
    mock = Mock()
    monkeypatch.setattr(worker, "_launch", mock)
    monkeypatch.delenv("SASE_DISABLE_APPROVED_PLAN_WORKER")
    return mock


@pytest.mark.parametrize("surface", ["gate", "tui", "cli", "failure", "no-sponsor"])
def test_tale_worker_launch(
    tmp_path: Path,
    launch: Mock,
    surface: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.main.plan_direct_approval_run import _archive_plan

    monkeypatch.setattr("sase.bead.sync.push_bead_work_launch_async", lambda _: None)
    origin = _seed_plans_origin(tmp_path)
    checkout = tmp_path / "proj_10"
    plans = checkout / "sase/repos/plans"
    clone(origin, plans)
    data = {"agent_project_file": str(tmp_path / "projects/demo/demo.sase")}
    if surface == "failure":
        launch.side_effect = OSError("private-filename")
    with _archive_harness(tmp_path, origin=origin, checkout=checkout, plans=plans):
        source = tmp_path / "approved_plan.md"
        if surface != "no-sponsor":
            source.write_text(
                VALID_TALE_PLAN.replace("tier: tale", "tier: tale\nbead: demo-1")
            )
        if surface == "cli":
            monkeypatch.setattr(
                "sase._plan_approval_side_effects.preflight_plan_archive_credential",
                Mock(),
            )
            _, saved = _archive_plan(
                replace(make_direct_plan(), project="demo"), source
            )
        else:
            saved = dict(ARCHIVE_SURFACES).get(surface, ARCHIVE_SURFACES[0][1])(
                data, source, "tale"
            )
    assert saved and Path(saved).is_file()
    if surface == "no-sponsor":
        launch.assert_not_called()
    else:
        launch.assert_called_once_with("demo", "plan:202608/approved_plan.md")


def test_epic_creation_and_resume_dispatch_after_push(
    project_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    launch: Mock,
) -> None:
    sidecar = tmp_path / "archive"
    with BeadProject.init(sidecar, beads_dirname="beads") as project:
        task = project.create("Sponsor", IssueType.TASK, task_type="bug", size="small")
    store = SddStore("sidecar_repos", sidecar, sidecar)
    context = BeadOperationContext(
        project_dir,
        BeadsLocation(sidecar, "beads", store.storage, store),
        project_key="demo",
        primary_workspace=project_dir,
    )
    source = project_dir / "epic.md"
    source.write_text(epic_plan_with_parent(task.id))
    monkeypatch.setattr(
        "sase.bead.cli_work_from_plan_project.resolve_plan_file_parent_context",
        lambda *a, **kw: context,
    )
    monkeypatch.setattr(
        "sase.file_references.format_with_prettier", lambda content: content
    )
    monkeypatch.setattr(
        "sase.bead.cli_work_from_plan._commit_plan_file", lambda *a, **kw: True
    )
    monkeypatch.setattr(
        "sase.bead.cli_work_from_plan._write_and_commit_plan_file", write_plan_update
    )
    monkeypatch.setattr(
        "sase.bead.cli_work_handler.launch_epic_bead_work", lambda *a, **kw: True
    )
    calls = Mock()
    calls.attach_mock(launch, "dispatch")
    monkeypatch.setattr(
        "sase.bead.cli_work_from_plan._push_store_after_launch", calls.push
    )

    def run(*, dry_run: bool = False, no_push: bool = False) -> None:
        work_from_plan_file(
            str(source), dry_run=dry_run, yes=True, no_push=no_push, render=False
        )

    run(dry_run=True)
    launch.assert_not_called()
    run()
    ref = "plan:" + next(sidecar.glob("*/epic.md")).relative_to(sidecar).as_posix()
    run()
    assert launch.call_args_list == [call("demo", ref), call("demo", ref)]
    assert [item[0] for item in calls.mock_calls] == [
        "push",
        "dispatch",
        "push",
        "dispatch",
    ]
    run(no_push=True)
    assert launch.call_count == 2
