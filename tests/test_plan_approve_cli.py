"""Tests for the response ``sase plan approve`` writes for a pending plan."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from sase._plan_archive_approval import _ApprovedPlanArchive
from sase.main.plan_approve_cli import _approve_plan_from_cli
from sase.notifications.store import load_notifications
from sase.plan_approval_actions import PlanApprovalActionError
from tests._plan_approve_cli_helpers import (
    append_plan_notification,
    make_response_dir,
    visible_plan_agents,  # noqa: F401 (registers the autouse fixture)
    write_plan_file,
)
from tests.sdd_policy_helpers import patched_sdd_policy
from tests.workspace_lease_helpers import patched_operational_lease


@pytest.mark.parametrize(
    ("kind", "expected_json", "expected_meta_action"),
    [
        (
            "approve",
            {"action": "approve", "commit_plan": False, "run_coder": True},
            "approve",
        ),
        (
            "tale",
            {"action": "approve", "commit_plan": True, "run_coder": True},
            "tale",
        ),
        (
            "commit",
            {"action": "approve", "commit_plan": True, "run_coder": False},
            "commit",
        ),
    ],
)
def test_plan_approve_by_unique_prefix_writes_protocol_json_and_meta(
    tmp_path: Path,
    kind: str,
    expected_json: dict[str, object],
    expected_meta_action: str,
) -> None:
    response_dir = make_response_dir(tmp_path)
    plan = write_plan_file(tmp_path)
    (response_dir.parent / "agent_meta.json").write_text(
        json.dumps({"name": "planner"}),
        encoding="utf-8",
    )
    append_plan_notification("abcdef12-plan", plan, response_dir)

    saved_plan_path = str(tmp_path / "sdd" / "plans" / "202608" / f"{kind}.md")
    with patch(
        "sase.plan_approval_actions._archive_plan_for_approval",
        return_value=_ApprovedPlanArchive(
            saved_plan_path,
            f"plan:202608/{kind}.md",
        ),
    ):
        result = _approve_plan_from_cli(selector="abcdef12", kind=kind)

    expected = dict(expected_json)
    if expected.get("commit_plan") is True:
        expected.update(
            {
                "plan_archive_owner": "host",
                "plan_archive_state": "archived",
                "plan_archive_protocol": "host_v2",
                "plan_archive_ref": f"plan:202608/{kind}.md",
                "saved_plan_path": saved_plan_path,
            }
        )
    else:
        expected.update(
            {
                "plan_archive_owner": "none",
                "plan_archive_state": "not_requested",
            }
        )
    assert result.notification_id == "abcdef12-plan"
    assert result.response_json == expected
    assert json.loads((response_dir / "plan_response.json").read_text()) == expected
    meta = json.loads((response_dir.parent / "agent_meta.json").read_text())
    assert meta["plan_approved"] is True
    assert meta["plan_action"] == expected_meta_action


def test_epic_authored_plan_can_be_downgraded_to_tale(tmp_path: Path) -> None:
    response_dir = make_response_dir(tmp_path)
    plan = write_plan_file(tmp_path)
    append_plan_notification("abcdef12-plan", plan, response_dir)

    saved_plan_path = str(tmp_path / "sdd" / "plans" / "202608" / "tale.md")
    with patch(
        "sase.plan_approval_actions._archive_plan_for_approval",
        return_value=_ApprovedPlanArchive(saved_plan_path, "plan:202608/tale.md"),
    ):
        result = _approve_plan_from_cli(selector="abcdef12", kind="tale")

    assert result.response_json == {
        "action": "approve",
        "commit_plan": True,
        "run_coder": True,
        "plan_archive_owner": "host",
        "plan_archive_state": "archived",
        "plan_archive_protocol": "host_v2",
        "plan_archive_ref": "plan:202608/tale.md",
        "saved_plan_path": saved_plan_path,
    }


def test_plan_approve_marks_shared_action_handled(tmp_path: Path) -> None:
    """CLI/mobile approval flips the shared action to already_handled."""
    from sase.notifications.pending_actions import read_pending_action_store

    response_dir = make_response_dir(tmp_path)
    plan = write_plan_file(tmp_path)
    append_plan_notification("abcdef12-plan", plan, response_dir)

    _approve_plan_from_cli(selector="abcdef12", kind="approve")

    entry = read_pending_action_store()["actions"]["abcdef12"]
    assert entry["state"] == "already_handled"
    assert entry["handled_source"] == "plan_response"
    assert entry["handled_action"] == "approve"


def test_plan_approve_can_include_coder_prompt_and_model(tmp_path: Path) -> None:
    response_dir = make_response_dir(tmp_path)
    plan = write_plan_file(tmp_path)
    append_plan_notification("abcdef12-plan", plan, response_dir)

    result = _approve_plan_from_cli(
        selector="abcdef12",
        kind="approve",
        coder_prompt="Focus on tests",
        coder_model="worker",
    )

    assert result.response_json == {
        "action": "approve",
        "commit_plan": False,
        "run_coder": True,
        "coder_prompt": "Focus on tests",
        "coder_model": "worker",
        "plan_archive_owner": "none",
        "plan_archive_state": "not_requested",
    }
    [notification] = load_notifications(include_dismissed=True)
    assert notification.dismissed is True


def test_plan_approve_can_include_wait_spec(tmp_path: Path) -> None:
    response_dir = make_response_dir(tmp_path)
    plan = write_plan_file(tmp_path)
    append_plan_notification("abcdef12-plan", plan, response_dir)

    result = _approve_plan_from_cli(
        selector="abcdef12",
        kind="approve",
        wait="sase-s7.2,bead=sase-64.3,hood=sase-11l,sase-s7.2",
    )

    assert result.response_json == {
        "action": "approve",
        "commit_plan": False,
        "run_coder": True,
        "wait_agents": ["sase-s7.2"],
        "wait_beads": ["sase-64.3"],
        "wait_hoods": ["sase-11l"],
        "plan_archive_owner": "none",
        "plan_archive_state": "not_requested",
    }
    assert json.loads((response_dir / "plan_response.json").read_text())[
        "wait_beads"
    ] == ["sase-64.3"]
    assert json.loads((response_dir / "plan_response.json").read_text())[
        "wait_hoods"
    ] == ["sase-11l"]


def test_plan_approve_duplicate_response_conflicts_without_overwrite(
    tmp_path: Path,
) -> None:
    response_dir = make_response_dir(tmp_path)
    plan = write_plan_file(tmp_path)
    response_path = response_dir / "plan_response.json"
    response_path.write_text('{"action":"approve"}\n', encoding="utf-8")
    append_plan_notification("abcdef12-plan", plan, response_dir)

    with pytest.raises(PlanApprovalActionError) as exc_info:
        _approve_plan_from_cli(selector="abcdef12", kind="approve")

    assert exc_info.value.code == "conflict_already_handled"
    assert response_path.read_text(encoding="utf-8") == '{"action":"approve"}\n'


def test_plan_approve_missing_response_dir_is_actionable(tmp_path: Path) -> None:
    missing_response_dir = tmp_path / "missing"
    plan = write_plan_file(tmp_path)
    append_plan_notification("abcdef12-plan", plan, missing_response_dir)

    with pytest.raises(PlanApprovalActionError) as exc_info:
        _approve_plan_from_cli(selector="abcdef12", kind="approve")

    assert exc_info.value.code == "invalid_request"
    assert "response_dir is missing" in str(exc_info.value)


def test_plan_approve_archives_sdd_path_and_refreshes_index(
    tmp_path: Path,
) -> None:
    response_dir = make_response_dir(tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    plan = write_plan_file(tmp_path)
    (response_dir.parent / "agent_meta.json").write_text(
        json.dumps({"name": "planner"}),
        encoding="utf-8",
    )
    append_plan_notification(
        "abcdef12-plan",
        plan,
        response_dir,
        project_dir=workspace,
    )

    with (
        patched_operational_lease(workspace),
        patched_sdd_policy("in_tree"),
        patch("sase.sdd.files.get_yyyymm", return_value="202606"),
        patch("sase.sdd.files.ensure_bare_git_sdd_initialized") as ensure_sdd,
        patch(
            "sase.file_references.format_with_prettier",
            side_effect=lambda raw: raw,
        ),
        patch(
            "sase.plan_approval_actions.update_agent_artifact_index_for_marker_mutation"
        ) as update_index,
    ):
        result = _approve_plan_from_cli(selector="abcdef12", kind="tale")

    saved = str(workspace / "sdd" / "plans" / "202606" / "plan.md")
    assert result.response_json["saved_plan_path"] == saved
    assert result.response_json["plan_archive_ref"] == "plan:202606/plan.md"
    assert result.response_json["plan_archive_protocol"] == "host_v2"
    assert (
        json.loads((response_dir / "plan_response.json").read_text())["saved_plan_path"]
        == saved
    )
    assert Path(saved).is_file()
    assert "tier: tale" in Path(saved).read_text(encoding="utf-8")
    meta = json.loads((response_dir.parent / "agent_meta.json").read_text())
    assert meta["plan_action"] == "tale"
    ensure_sdd.assert_called_once_with(str(workspace), commit=True, push=False)
    update_index.assert_called_once_with(response_dir.parent)
