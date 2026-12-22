"""Plan model preflight and coder-preview tests for approval dry runs."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from sase.core.time import get_timezone
from sase.main.plan_approve_pending import approve_pending_plan
from sase.main.plan_pending import PendingPlan
from sase.notification_gates.service import create_gate
from sase.notifications.models import Notification
from sase.notifications.store import load_notifications
from sase.plan_approval_actions import PlanApprovalActionError
from sase.plan_gate import build_plan_approval_gate_spec
from tests._plan_approve_render_helpers import (
    no_color,  # noqa: F401 (registers the autouse fixture)
    read_output,
)
from tests._plan_gate_fixtures import (
    plan_gate_home,  # noqa: F401
    write_plan,
)
from tests._plan_model_validation_helpers import epic_with_land_model, tale_with_model
from tests.plan_validation_helpers import VALID_EPIC_PLAN


def _pending_from_notification(
    notification: Notification,
    *,
    name: str,
    title: str,
    tier: str,
    bundle_plan_path: str | None = None,
) -> PendingPlan:
    return PendingPlan(
        notification=notification,
        name=name,
        display_name=name,
        archive_path=None,
        bundle_plan_path=bundle_plan_path,
        title=title,
        tier=tier,
        agent="planner",
        age="1m",
    )


def _legacy_pending(
    gate_home: Path,
    *,
    name: str,
    content: str,
    tier: str,
    action: str,
) -> tuple[PendingPlan, Path]:
    response_dir = gate_home / f"{name}-response"
    response_dir.mkdir()
    (response_dir / "plan_request.json").write_text("{}", encoding="utf-8")
    plan_file = write_plan(gate_home, f"{name}.md", content)
    notification = Notification(
        id=f"legacy-{name}",
        timestamp=datetime.now(get_timezone()).isoformat(),
        sender="plan" if action == "PlanApproval" else "epic",
        files=[str(plan_file)],
        action=action,
        action_data={"response_dir": str(response_dir)},
    )
    return (
        _pending_from_notification(
            notification, name=name, title="Legacy pending", tier=tier
        ),
        response_dir,
    )


def test_live_gate_dry_run_matches_preflight_and_handles_cross_tier(
    gate_home: Path,
) -> None:
    bad_tale = write_plan(gate_home, "bad-dry.md", tale_with_model('"@missing"'))
    tale_gate = create_gate(build_plan_approval_gate_spec(bad_tale, "dry-bad-1"))
    notifications = load_notifications()
    tale_notif = next(n for n in notifications if n.id == tale_gate.notification_id)
    pending = PendingPlan(
        notification=tale_notif,
        name="bad-dry",
        display_name="bad-dry",
        archive_path=None,
        bundle_plan_path=str(tale_gate.bundle_path / "plan.md"),
        title="Bad dry run",
        tier="tale",
        agent="planner",
        age="1m",
    )

    with pytest.raises(PlanApprovalActionError) as exc_info:
        approve_pending_plan(
            pending,
            selector="dry-bad-1",
            kind=None,
            coder_prompt=None,
            coder_model=None,
            wait=None,
            dry_run=True,
            project=None,
        )
    assert exc_info.value.code == "invalid_model"
    assert "@missing" in str(exc_info.value)

    # Rescued by -m override, custom prompt %model, or commit-only:
    approve_pending_plan(
        pending,
        selector="dry-bad-1",
        kind=None,
        coder_prompt=None,
        coder_model="claude/opus@xhigh",
        wait=None,
        dry_run=True,
        project=None,
    )
    approve_pending_plan(
        pending,
        selector="dry-bad-1",
        kind=None,
        coder_prompt="%model:claude/opus@xhigh\nGo",
        coder_model=None,
        wait=None,
        dry_run=True,
        project=None,
    )
    approve_pending_plan(
        pending,
        selector="dry-bad-1",
        kind="commit",
        coder_prompt=None,
        coder_model=None,
        wait=None,
        dry_run=True,
        project=None,
    )
    assert not tale_gate.response_path.exists()

    # Neutral EpicApproval has no tale option; dry-run matches execution.
    epic_plan = write_plan(gate_home, "epic-dry.md", epic_with_land_model('"@missing"'))
    epic_gate = create_gate(build_plan_approval_gate_spec(epic_plan, "dry-epic-1"))
    epic_notif = next(
        n for n in load_notifications() if n.id == epic_gate.notification_id
    )
    epic_pending = PendingPlan(
        notification=epic_notif,
        name="epic-dry",
        display_name="epic-dry",
        archive_path=None,
        bundle_plan_path=str(epic_gate.bundle_path / "plan.md"),
        title="Epic dry run",
        tier="epic",
        agent="planner",
        age="1m",
    )
    with pytest.raises(PlanApprovalActionError) as epic_exc:
        approve_pending_plan(
            epic_pending,
            selector="dry-epic-1",
            kind="tale",
            coder_prompt=None,
            coder_model=None,
            wait=None,
            dry_run=True,
            project=None,
        )
    assert epic_exc.value.code == "unsupported_action"
    assert not epic_gate.response_path.exists()


def test_legacy_epic_to_tale_dry_run_strips_land_model(
    gate_home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pending, response_dir = _legacy_pending(
        gate_home,
        name="legacy-epic-dry",
        content=epic_with_land_model('"@missing"'),
        tier="epic",
        action="EpicApproval",
    )

    approve_pending_plan(
        pending,
        selector="legacy-epic-dry",
        kind="tale",
        coder_prompt=None,
        coder_model=None,
        wait=None,
        dry_run=True,
        project=None,
    )

    out, err = read_output(capsys)
    assert err == ""
    assert "coder   %model:@medium" in out
    assert "the gate turn launches the coder" in out
    assert (response_dir / "plan_request.json").is_file()
    assert not (response_dir / "plan_response.json").exists()


def test_live_gate_dry_run_coder_preview_lines(
    gate_home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = write_plan(gate_home, "preview.md", tale_with_model("claude/opus@xhigh"))
    gate = create_gate(build_plan_approval_gate_spec(plan, "preview-1"))
    notification = next(n for n in load_notifications() if n.id == gate.notification_id)
    pending = _pending_from_notification(
        notification,
        name="preview",
        title="Preview coder",
        tier="tale",
        bundle_plan_path=str(gate.bundle_path / "plan.md"),
    )

    approve_pending_plan(
        pending,
        selector="preview-1",
        kind=None,
        coder_prompt=None,
        coder_model=None,
        wait=None,
        dry_run=True,
        project=None,
    )
    out, err = read_output(capsys)
    assert err == ""
    assert "coder   %model:claude/opus@xhigh" in out
    assert "the gate turn launches the coder" in out
    assert not gate.response_path.exists()

    approve_pending_plan(
        pending,
        selector="preview-1",
        kind=None,
        coder_prompt=None,
        coder_model="sonnet",
        wait=None,
        dry_run=True,
        project=None,
    )
    out, _ = read_output(capsys)
    assert "coder   %model:sonnet" in out
    assert not gate.response_path.exists()

    approve_pending_plan(
        pending,
        selector="preview-1",
        kind=None,
        coder_prompt="%model:custom\nGo",
        coder_model=None,
        wait=None,
        dry_run=True,
        project=None,
    )
    out, _ = read_output(capsys)
    assert "coder   %model:custom" in out
    assert not gate.response_path.exists()

    approve_pending_plan(
        pending,
        selector="preview-1",
        kind="commit",
        coder_prompt=None,
        coder_model=None,
        wait=None,
        dry_run=True,
        project=None,
    )
    out, _ = read_output(capsys)
    assert "coder   " not in out
    assert "the gate turn launches the coder" not in out
    assert not gate.response_path.exists()


def test_neutral_epic_dry_run_omits_coder(
    gate_home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    epic_plan = write_plan(gate_home, "epic-preview.md", VALID_EPIC_PLAN)
    epic_gate = create_gate(build_plan_approval_gate_spec(epic_plan, "epic-preview-1"))
    notification = next(
        n for n in load_notifications() if n.id == epic_gate.notification_id
    )
    pending = _pending_from_notification(
        notification,
        name="epic-preview",
        title="Epic preview",
        tier="epic",
        bundle_plan_path=str(epic_gate.bundle_path / "plan.md"),
    )

    for kind in ("epic", "approve"):
        approve_pending_plan(
            pending,
            selector="epic-preview-1",
            kind=kind,
            coder_prompt=None,
            coder_model="sonnet",
            wait=None,
            dry_run=True,
            project=None,
        )
        out, err = read_output(capsys)
        assert err == ""
        assert "coder   " not in out
        assert "the gate turn launches the coder" not in out
        assert not epic_gate.response_path.exists()
