"""Helpers for exercising finalizer close checks against real bead stores."""

from __future__ import annotations

from pathlib import Path

from sase.bead.model import IssueType
from sase.bead.project import BeadProject


def create_stamped_task(project_root: Path) -> str:
    """Create one in-progress task whose immutable close stamp requires a return."""

    if not (project_root / "sdd" / "beads").is_dir():
        with BeadProject.init(project_root):
            pass
    from tests.test_bead._task_close_fixture import STAMPED_CLI_SLUG

    with BeadProject(project_root) as project:
        issue = project.create(
            "Stamped finalizer task",
            IssueType.TASK,
            task_type=STAMPED_CLI_SLUG,
            task_type_fields={},
            size="small",
            creation_reason="Exercise host close validation on a real isolated bead.",
        )
        project.update(issue.id, status="in_progress")
    return issue.id


def record_task_return(project_root: Path, issue_id: str, *, no_evidence: bool) -> None:
    """Record a valid return on the fixture task, optionally using its reason branch."""

    with BeadProject(project_root) as project:
        if no_evidence:
            project.record_return(
                issue_id,
                outcome="done",
                summary="Recorded a reason-only return",
                verify="Retry the final close",
                no_evidence="No published reference is available",
            )
        else:
            project.record_return(
                issue_id,
                outcome="done",
                summary="Recorded a return with evidence",
                verify="Retry the final close",
                evidence=["abcdef1"],
            )
