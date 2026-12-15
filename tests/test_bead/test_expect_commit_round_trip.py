"""Round trips for the phase ``expect_commit`` opt-out across the bead wire."""

from __future__ import annotations

from typing import Any

import pytest

from sase.bead.cli_detail_json import issue_to_wire_dict
from sase.bead.model import Issue, IssueType, PhaseSize
from sase.bead.project import BeadProject
from sase.bead.work_plan import (
    _build_epic_work_plan_from_issues,
    _issue_to_wire_dict,
    _plan_from_payload,
    build_epic_work_plan_from_beads_dir,
)
from sase.core.bead_wire import issue_from_dict


def _epic_with_phases(project: BeadProject) -> tuple[Issue, Issue, Issue]:
    epic = project.create("Epic", IssueType.PLAN)
    opted_out = project.create(
        "Verify only",
        IssueType.PHASE,
        parent_id=epic.id,
        size=PhaseSize.XSMALL,
        expect_commit=False,
    )
    default = project.create(
        "Code",
        IssueType.PHASE,
        parent_id=epic.id,
        size=PhaseSize.SMALL,
    )
    return epic, opted_out, default


def test_project_create_persists_the_phase_opt_out(project: BeadProject) -> None:
    epic, opted_out, default = _epic_with_phases(project)

    assert epic.expect_commit is True
    assert opted_out.expect_commit is False
    assert default.expect_commit is True
    assert project.show(opted_out.id).expect_commit is False
    assert project.show(default.id).expect_commit is True

    # Only the opt-out is ever written to the shared JSON schema.
    assert issue_to_wire_dict(project.show(opted_out.id))["expect_commit"] is False
    assert "expect_commit" not in issue_to_wire_dict(project.show(default.id))


@pytest.mark.parametrize("issue_type", [IssueType.PLAN, IssueType.TASK])
def test_project_create_rejects_the_opt_out_off_phases(
    project: BeadProject, issue_type: IssueType
) -> None:
    extra: dict[str, Any] = (
        {"size": PhaseSize.SMALL, "task_type": "bug"}
        if issue_type == IssueType.TASK
        else {}
    )
    with pytest.raises(ValueError, match="Only phase issues can opt out"):
        project.create("Not a phase", issue_type, expect_commit=False, **extra)
    assert project.list_issues() == []


def test_work_plan_carries_the_phase_opt_out(project: BeadProject) -> None:
    epic, opted_out, default = _epic_with_phases(project)

    from_store = build_epic_work_plan_from_beads_dir(project.beads_dir, epic.id)
    from_issues = _build_epic_work_plan_from_issues(
        [project.show(epic.id), project.show(opted_out.id), project.show(default.id)],
        epic.id,
    )
    for plan in (from_store, from_issues):
        by_bead = {
            assignment.bead_id: assignment for wave in plan.waves for assignment in wave
        }
        assert by_bead[opted_out.id].expect_commit is False
        assert by_bead[default.id].expect_commit is True


def test_legacy_payloads_keep_the_default_expectation() -> None:
    legacy = issue_from_dict(
        {
            "id": "sase-1.1",
            "title": "Legacy phase",
            "issue_type": "phase",
            "parent_id": "sase-1",
        }
    )
    assert legacy.expect_commit is True
    assert "expect_commit" not in _issue_to_wire_dict(legacy)
    null = issue_from_dict(
        {
            "id": "sase-1.2",
            "title": "Null",
            "parent_id": "sase-1",
            "expect_commit": None,
        }
    )
    assert null.expect_commit is True

    plan = _plan_from_payload(
        {
            "epic_id": "e1",
            "phase_bead_ids": ["p1"],
            "waves": [
                [
                    {
                        "bead_id": "p1",
                        "agent_name": "p1",
                        "waits_on": [],
                        "blocker_bead_ids": [],
                        "wave": 0,
                    }
                ]
            ],
            "land_agent_name": "e1.land",
            "land_waits_on": ["p1"],
        }
    )
    assert plan.waves[0][0].expect_commit is True


def test_issue_model_mirrors_core_opt_out_validation() -> None:
    phase = Issue(id="sase-1.1", title="Phase", parent_id="sase-1", expect_commit=False)
    phase.validate()
    assert _issue_to_wire_dict(phase)["expect_commit"] is False

    task = Issue(
        id="sase-2",
        title="Task",
        issue_type=IssueType.TASK,
        size=PhaseSize.SMALL,
        task_type="bug",
        expect_commit=False,
    )
    with pytest.raises(ValueError, match="Only phase issues can opt out"):
        task.validate()
