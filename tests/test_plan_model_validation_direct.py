"""Plan model preflight tests for direct plan approval."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from sase.main.plan_approve_cli import _approve_plan_from_cli
from sase.main.plan_direct_approval import (
    DirectApprovalRefusal,
    DirectApprovalRefused,
    DirectApprovalRequest,
    resolve_direct_approval,
)
from sase.main.plan_direct_approval_recovery import CoderRecovery
from sase.main.plan_pending_diagnosis import PlanGateHistory
from tests._plan_approve_render_helpers import (
    no_color,  # noqa: F401 (registers the autouse fixture)
)
from tests._plan_model_validation_helpers import epic_with_land_model, tale_with_model


def test_direct_approval_refuses_invalid_model_and_allows_rescues(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = tmp_path / "bad_direct.md"
    plan.write_text(tale_with_model('"@missing"'), encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    refusal = resolve_direct_approval(
        DirectApprovalRequest(selector=str(plan), project="demo")
    )
    assert isinstance(refusal, DirectApprovalRefusal)
    assert refusal.code == "invalid_model"
    assert "@missing" in "\n".join(refusal.detail_lines)
    assert f"sase plan approve {plan} -m <model>" in refusal.hints

    # --dry-run via CLI path raises DirectApprovalRefused with invalid_model:
    with pytest.raises(DirectApprovalRefused) as dry_exc:
        _approve_plan_from_cli(
            selector=str(plan),
            kind=None,
            dry_run=True,
            project="demo",
        )
    assert dry_exc.value.refusal.code == "invalid_model"

    # Worker sentinel does not bypass preflight:
    worker_refusal = resolve_direct_approval(
        DirectApprovalRequest(selector=str(plan), project="demo", coder_model="worker")
    )
    assert isinstance(worker_refusal, DirectApprovalRefusal)
    assert worker_refusal.code == "invalid_model"

    # Commit-only, -m override, and custom prompt %model all succeed:
    for kwargs in (
        {"kind": "commit", "kind_explicit": True},
        {"coder_model": "claude/opus@xhigh"},
        {"coder_prompt": "%model:claude/opus@xhigh work"},
    ):
        outcome = resolve_direct_approval(
            DirectApprovalRequest(selector=str(plan), project="demo", **kwargs)
        )
        assert not isinstance(outcome, (DirectApprovalRefusal, type(None)))


def test_direct_approval_recovery_refuses_invalid_model(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = tmp_path / "bad_recovery.md"
    plan.write_text(tale_with_model('"@missing"'), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    recovery = CoderRecovery(
        verdict="recover",
        plan_argument=str(plan),
        approved_action="tale",
        approved_age="5m",
        prior_coders=(),
    )

    with (
        patch(
            "sase.main.plan_pending_diagnosis.classify_plan_gate_history",
            return_value=PlanGateHistory(kind="direct", action="tale"),
        ),
        patch(
            "sase.main.plan_direct_approval_recovery.evaluate_approval_recovery",
            return_value=recovery,
        ),
    ):
        refusal = resolve_direct_approval(
            DirectApprovalRequest(selector=str(plan), project="demo")
        )

    assert isinstance(refusal, DirectApprovalRefusal)
    assert refusal.code == "invalid_model"
    assert "@missing" in "\n".join(refusal.detail_lines)


def test_direct_approval_cross_tier_epic_to_tale_ignores_epic_land_model(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = tmp_path / "epic_land_model.md"
    plan.write_text(epic_with_land_model('"@missing"'), encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    outcome = resolve_direct_approval(
        DirectApprovalRequest(
            selector=str(plan),
            kind="tale",
            kind_explicit=True,
            project="demo",
        )
    )
    assert not isinstance(outcome, (DirectApprovalRefusal, type(None)))
    assert outcome.model_directive == "@medium"
