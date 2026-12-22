"""Plan model preflight tests for live-gate and legacy approval execution."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from sase._plan_archive_approval import _ApprovedPlanArchive
from sase.notification_gates.executor import execute_gate_selection
from sase.notification_gates.models import GateError
from sase.notification_gates.service import create_gate
from sase.notifications.store import load_notifications
from sase.plan_approval_actions import (
    PlanApprovalActionContext,
    PlanApprovalActionError,
    execute_plan_approval_response,
)
from sase.plan_gate import build_plan_approval_gate_spec
from tests._plan_approve_render_helpers import (
    no_color,  # noqa: F401 (registers the autouse fixture)
)
from tests._plan_gate_fixtures import (
    plan_gate_home,  # noqa: F401
    write_plan,
)
from tests._plan_model_validation_helpers import tale_with_model


def _legacy_execute_context(
    tmp_path: Path, content: str
) -> tuple[PlanApprovalActionContext, Path]:
    response_dir = tmp_path / "agent" / "plan_approval"
    response_dir.mkdir(parents=True)
    (response_dir / "plan_request.json").write_text("{}", encoding="utf-8")
    (response_dir.parent / "agent_meta.json").write_text("{}", encoding="utf-8")
    plan = tmp_path / "plan.md"
    plan.write_text(content, encoding="utf-8")
    return (
        PlanApprovalActionContext(
            id="notif-legacy-model",
            host_files=(str(plan),),
            host_action_data={
                "response_dir": str(response_dir),
                "project_dir": str(tmp_path / "workspace"),
            },
        ),
        response_dir,
    )


def test_live_gate_preflight_blocks_invalid_model_before_acceptance(
    gate_home: Path,
) -> None:
    plan = write_plan(gate_home, "bad-gate.md", tale_with_model('"@missing"'))
    gate = create_gate(build_plan_approval_gate_spec(plan, "bad-model-gate"))

    with (
        patch("sase.plan_approval_actions._archive_plan_for_approval") as archive,
        pytest.raises(GateError) as exc_info,
    ):
        execute_gate_selection(gate.bundle_path, ["approve", "commit"])

    assert exc_info.value.code == "invalid_model"
    assert "@missing" in str(exc_info.value)
    assert "Pass `-m <model>`" in str(exc_info.value)
    archive.assert_not_called()
    assert not gate.response_path.exists()
    assert len(load_notifications()) == 1


def test_live_gate_preflight_rejects_worker_sentinel_when_plan_model_invalid(
    gate_home: Path,
) -> None:
    plan = write_plan(gate_home, "worker-gate.md", tale_with_model('"@missing"'))
    gate = create_gate(build_plan_approval_gate_spec(plan, "worker-gate"))

    with pytest.raises(GateError) as exc_info:
        execute_gate_selection(
            gate.bundle_path,
            ["approve"],
            {"coder_model": "worker"},
        )

    assert exc_info.value.code == "invalid_model"
    assert not gate.response_path.exists()


@pytest.mark.parametrize(
    ("selected_option_ids", "input_data"),
    [
        (["commit"], None),
        (["approve", "commit"], {"coder_model": "claude/opus@xhigh"}),
        (["approve"], {"coder_prompt": "%model:claude/opus@xhigh\nGo"}),
    ],
    ids=["commit-only", "model-override", "custom-prompt-model"],
)
def test_live_gate_preflight_allows_commit_and_valid_overrides(
    gate_home: Path,
    selected_option_ids: list[str],
    input_data: dict[str, object] | None,
) -> None:
    plan = write_plan(gate_home, "rescue-gate.md", tale_with_model('"@missing"'))
    gate = create_gate(build_plan_approval_gate_spec(plan, "rescue-gate"))

    with patch(
        "sase.plan_approval_actions._archive_plan_for_approval",
        return_value=str(gate_home / "saved-rescue.md"),
    ):
        execution = execute_gate_selection(
            gate.bundle_path,
            selected_option_ids,
            input_data,
        )

    assert execution.response["selected_option_ids"] == selected_option_ids
    assert gate.response_path.is_file()


def test_live_gate_preflight_with_decisions_reads_normalized_option_inputs(
    gate_home: Path,
) -> None:
    content = """---
tier: tale
title: Decision gate with bad model
goal: Verify preflight extracts coder_model from normalized option_inputs
size: medium
model: "@missing"
decisions:
  keep_flag:
    ask: Keep the flag?
    default: true
---
# Plan

> [!decision] keep_flag = yes
> Keep it.

> [!decision] keep_flag = no
> Drop it.
"""
    plan = write_plan(gate_home, "decision-bad-model.md", content)
    gate = create_gate(build_plan_approval_gate_spec(plan, "decision-bad-model"))

    with pytest.raises(GateError) as exc_info:
        execute_gate_selection(gate.bundle_path, ["approve", "commit"], source="cli")
    assert exc_info.value.code == "invalid_model"
    assert not gate.response_path.exists()

    with patch(
        "sase.plan_approval_actions._archive_plan_for_approval",
        return_value=str(gate_home / "saved-decision.md"),
    ):
        execution = execute_gate_selection(
            gate.bundle_path,
            ["approve", "commit"],
            {"coder_model": "claude/opus@xhigh"},
            source="cli",
        )
    assert execution.response["selected_option_ids"] == ["approve", "commit"]
    assert gate.response_path.is_file()


def test_legacy_execute_refuses_invalid_model_before_writes(tmp_path: Path) -> None:
    context, response_dir = _legacy_execute_context(
        tmp_path, tale_with_model('"@missing"')
    )

    with (
        patch("sase.plan_approval_actions._archive_plan_for_approval") as archive,
        pytest.raises(PlanApprovalActionError) as exc_info,
    ):
        execute_plan_approval_response(context, "tale")

    assert exc_info.value.code == "invalid_model"
    assert "@missing" in str(exc_info.value)
    assert "Pass `-m <model>`" in str(exc_info.value)
    archive.assert_not_called()
    assert (response_dir / "plan_request.json").is_file()
    assert not (response_dir / "plan_response.json").exists()


@pytest.mark.parametrize(
    ("choice", "kwargs"),
    [
        ("commit", {}),
        ("tale", {"coder_model": "claude/opus@xhigh"}),
        ("tale", {"coder_prompt": "%model:claude/opus@xhigh\nGo"}),
    ],
    ids=["commit-only", "picker", "custom-prompt"],
)
def test_legacy_execute_rescues_invalid_model(
    tmp_path: Path,
    choice: str,
    kwargs: dict[str, str],
) -> None:
    context, response_dir = _legacy_execute_context(
        tmp_path, tale_with_model('"@missing"')
    )
    saved_plan_path = str(tmp_path / "sdd" / "plans" / "202612" / "rescued.md")

    with patch(
        "sase.plan_approval_actions._archive_plan_for_approval",
        return_value=_ApprovedPlanArchive(
            saved_plan_path,
            "plan:202612/rescued.md",
        ),
    ) as archive:
        result = execute_plan_approval_response(context, choice, **kwargs)

    archive.assert_called()
    assert result.response_json["action"] == "approve"
    assert result.response_json["run_coder"] is (choice != "commit")
    assert (response_dir / "plan_response.json").is_file()
