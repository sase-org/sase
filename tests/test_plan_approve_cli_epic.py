"""Tests for epic and legend approval through ``sase plan approve``."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from sase.main.plan_approve_cli import _approve_plan_from_cli
from sase.notifications.store import load_notifications
from sase.plan_approval_actions import PlanApprovalValidationError
from tests._plan_approve_cli_helpers import (
    append_plan_notification,
    make_response_dir,
    visible_plan_agents,  # noqa: F401 (registers the autouse fixture)
    write_plan_file,
)
from tests.plan_validation_helpers import (
    VALID_EPIC_PLAN,
    VALID_LEGEND_PLAN,
    VALID_TALE_PLAN,
)


def test_plan_approve_omitted_kind_guards_epic_plan(tmp_path: Path) -> None:
    response_dir = make_response_dir(tmp_path)
    plan = write_plan_file(tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    append_plan_notification(
        "abcdef12-plan",
        plan,
        response_dir,
        project_dir=workspace,
    )

    from sase.main.plan_direct_approval import DirectApprovalRefused

    with pytest.raises(DirectApprovalRefused) as exc_info:
        _approve_plan_from_cli(selector="abcdef12", kind=None)

    assert exc_info.value.refusal.code == "epic_guard"
    assert "-k epic" in exc_info.value.refusal.detail_lines[0]


def test_cli_epic_approval_starts_monitor_after_claiming_ownership(
    tmp_path: Path,
) -> None:
    response_dir = make_response_dir(tmp_path)
    plan = write_plan_file(tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    agent_project_file = tmp_path / "projects" / "canonical" / "canonical.sase"
    append_plan_notification(
        "abcdef12-plan",
        plan,
        response_dir,
        project_dir=workspace,
        agent_project_file=agent_project_file,
    )

    def start_monitor(*_args: object, **_kwargs: object) -> object:
        response = json.loads((response_dir / "plan_response.json").read_text())
        assert response["epic_launch_owner"] == "host"
        return SimpleNamespace(monitor_id="mon-cli")

    with (
        patch(
            "sase.bead.epic_launch.resolve_epic_launch_project",
            return_value="canonical",
        ) as resolve_project,
        patch(
            "sase.running_field.get_workspace_directory",
            return_value=str(workspace),
        ),
        patch(
            "sase.bead.epic_launch.start_epic_launch_monitor",
            side_effect=start_monitor,
        ) as launch,
    ):
        result = _approve_plan_from_cli(selector="abcdef12", kind="epic")

    assert result.response_json["epic_launch_owner"] == "host"
    assert result.epic_launch_monitor_id == "mon-cli"
    assert resolve_project.call_count == 2
    resolve_project.assert_called_with(
        str(workspace),
        agent_project_file=str(agent_project_file),
    )
    launch.assert_called_once()
    assert launch.call_args.args == (str(plan),)
    assert launch.call_args.kwargs["project"] == "canonical"
    assert launch.call_args.kwargs["origin"] == "cli"


def test_failed_epic_gate_leaves_proposal_pending_and_retryable(
    tmp_path: Path,
) -> None:
    response_dir = make_response_dir(tmp_path)
    plan = write_plan_file(tmp_path)
    plan.write_text(VALID_TALE_PLAN, encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    append_plan_notification(
        "abcdef12-plan",
        plan,
        response_dir,
        project_dir=workspace,
    )

    with pytest.raises(PlanApprovalValidationError) as exc_info:
        _approve_plan_from_cli(selector="abcdef12", kind="epic")

    assert exc_info.value.code == "plan_validation_failed"
    assert "required-missing" in str(exc_info.value)
    assert not (response_dir / "plan_response.json").exists()
    assert (response_dir / "plan_request.json").is_file()
    [notification] = load_notifications(include_dismissed=True)
    assert notification.dismissed is False

    plan.write_text(VALID_EPIC_PLAN, encoding="utf-8")
    with (
        patch(
            "sase.bead.epic_launch.resolve_epic_launch_project",
            return_value="canonical",
        ),
        patch(
            "sase.running_field.get_workspace_directory",
            return_value=str(workspace),
        ),
        patch(
            "sase.bead.epic_launch.start_epic_launch_monitor",
            return_value=SimpleNamespace(monitor_id="mon-retry"),
        ),
    ):
        result = _approve_plan_from_cli(selector="abcdef12", kind="epic")

    assert result.response_json["action"] == "epic"
    assert (response_dir / "plan_response.json").is_file()
    [notification] = load_notifications(include_dismissed=True)
    assert notification.dismissed is True


def test_plan_approve_omitted_kind_guards_legend_plan(tmp_path: Path) -> None:
    response_dir = make_response_dir(tmp_path)
    plan = tmp_path / "legend.md"
    plan.write_text(VALID_LEGEND_PLAN, encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    append_plan_notification(
        "abcdef12-plan",
        plan,
        response_dir,
        project_dir=workspace,
    )

    from sase.main.plan_direct_approval import DirectApprovalRefused

    with pytest.raises(DirectApprovalRefused) as exc_info:
        _approve_plan_from_cli(selector="abcdef12", kind=None)

    assert exc_info.value.refusal.code == "epic_guard"
    assert "is a legend plan" in exc_info.value.refusal.header
    assert "-k legend" in exc_info.value.refusal.detail_lines[0]


def test_cli_legend_approval_starts_monitor_after_claiming_ownership(
    tmp_path: Path,
) -> None:
    response_dir = make_response_dir(tmp_path)
    plan = tmp_path / "legend.md"
    plan.write_text(VALID_LEGEND_PLAN, encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    agent_project_file = tmp_path / "projects" / "canonical" / "canonical.sase"
    append_plan_notification(
        "abcdef12-plan",
        plan,
        response_dir,
        project_dir=workspace,
        agent_project_file=agent_project_file,
    )

    def start_monitor(*_args: object, **_kwargs: object) -> object:
        response = json.loads((response_dir / "plan_response.json").read_text())
        assert response["action"] == "legend"
        assert response["epic_launch_owner"] == "host"
        return SimpleNamespace(monitor_id="mon-legend")

    with (
        patch(
            "sase.bead.epic_launch.resolve_epic_launch_project",
            return_value="canonical",
        ),
        patch(
            "sase.running_field.get_workspace_directory",
            return_value=str(workspace),
        ),
        patch(
            "sase.bead.epic_launch.start_epic_launch_monitor",
            side_effect=start_monitor,
        ),
    ):
        result = _approve_plan_from_cli(selector="abcdef12", kind="legend")

    assert result.response_json["action"] == "legend"
    assert result.response_json["epic_launch_owner"] == "host"
    assert result.epic_launch_monitor_id == "mon-legend"
