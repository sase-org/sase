"""Tests for ``sase plan approve`` when no plan selector is given."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.main.plan_approve_cli import _approve_plan_from_cli
from sase.plan_approval_actions import PlanApprovalActionError
from tests._plan_approve_cli_helpers import (
    append_plan_notification,
    make_response_dir,
    visible_plan_agents,  # noqa: F401 (registers the autouse fixture)
    write_plan_file,
)


def test_plan_approve_omitted_selector_succeeds_with_one_pending_plan(
    tmp_path: Path,
) -> None:
    response_dir = make_response_dir(tmp_path)
    plan = write_plan_file(tmp_path)
    append_plan_notification("abcdef12-plan", plan, response_dir)

    result = _approve_plan_from_cli(selector=None, kind="approve")

    assert result.notification_id == "abcdef12-plan"
    assert (response_dir / "plan_response.json").is_file()


def test_plan_approve_omitted_selector_ignores_orphaned_pending_plan(
    tmp_path: Path,
) -> None:
    visible_response_dir = make_response_dir(tmp_path, "visible")
    orphan_response_dir = make_response_dir(tmp_path, "orphan")
    visible_plan = write_plan_file(tmp_path, "visible.md")
    orphan_plan = write_plan_file(tmp_path, "orphan.md")
    append_plan_notification("abcdef12-plan", visible_plan, visible_response_dir)
    append_plan_notification(
        "12345678-plan",
        orphan_plan,
        orphan_response_dir,
        agent_name="orphan",
        agent_timestamp="20260613130000",
    )

    result = _approve_plan_from_cli(selector=None, kind="approve")

    assert result.notification_id == "abcdef12-plan"
    assert (visible_response_dir / "plan_response.json").is_file()
    assert not (orphan_response_dir / "plan_response.json").exists()


def test_plan_approve_omitted_selector_errors_with_zero_or_multiple(
    tmp_path: Path,
) -> None:
    with pytest.raises(PlanApprovalActionError) as no_pending:
        _approve_plan_from_cli(selector=None, kind="approve")
    assert no_pending.value.code == "missing_selector"
    assert "no pending plan proposals" in str(no_pending.value)

    first_response_dir = make_response_dir(tmp_path, "first")
    second_response_dir = make_response_dir(tmp_path, "second")
    first_plan = write_plan_file(tmp_path, "first.md")
    second_plan = write_plan_file(tmp_path, "second.md")
    append_plan_notification("abcdef12-plan", first_plan, first_response_dir)
    append_plan_notification("12345678-plan", second_plan, second_response_dir)

    with pytest.raises(PlanApprovalActionError) as multiple_pending:
        _approve_plan_from_cli(selector=None, kind="approve")
    assert multiple_pending.value.code == "missing_selector"
    assert "multiple pending plan proposals" in str(multiple_pending.value)
