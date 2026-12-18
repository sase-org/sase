"""Host-side authoring and approval-preflight plan model validation tests."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.llm_provider.load_balancing import rotation_state_path
from sase.main._plan_propose_validation import validate_plan_text
from sase.main.plan_approve_cli import _approve_plan_from_cli
from sase.main.plan_approve_pending import approve_pending_plan
from sase.main.plan_direct_approval import (
    DirectApprovalRefusal,
    DirectApprovalRefused,
    DirectApprovalRequest,
    resolve_direct_approval,
)
from sase.main.plan_direct_approval_recovery import CoderRecovery
from sase.main.plan_pending import PendingPlan
from sase.main.plan_pending_diagnosis import PlanGateHistory
from sase.main.plan_validate_handler import handle_plan_validate_command
from sase.notification_gates.executor import execute_gate_selection
from sase.notification_gates.models import GateError
from sase.notification_gates.service import create_gate
from sase.notifications.store import load_notifications
from sase.plan_approval_actions import PlanApprovalActionError
from sase.plan_gate import build_plan_approval_gate_spec
from sase.sdd.committed_plan_validation import (
    inspect_committed_plan,
    validate_plan_for_commit,
)
from sase.sdd.plan_validate import validate_plan
from tests._plan_gate_fixtures import (
    plan_gate_home,  # noqa: F401
    write_plan,
)
from tests.main.parser_cli_helpers import parse_sase_args
from tests.plan_validation_helpers import VALID_EPIC_PLAN, VALID_TALE_PLAN


def _tale_with_model(model: str) -> str:
    return VALID_TALE_PLAN.replace("size: small\n", f"size: medium\nmodel: {model}\n")


def _epic_with_phase_model(model: str) -> str:
    return VALID_EPIC_PLAN.replace(
        "    size: small\n",
        f"    size: small\n    model: {model}\n",
    )


def _epic_with_land_model(model: str) -> str:
    return VALID_EPIC_PLAN.replace(
        "title: Approved implementation\n",
        f"title: Approved implementation\nmodel: {model}\n",
    )


def _invoke_validate(argv: list[str]) -> int:
    args = parse_sase_args(["plan", "validate", *argv])
    with pytest.raises(SystemExit) as excinfo:
        handle_plan_validate_command(args)
    assert isinstance(excinfo.value.code, int)
    return excinfo.value.code


INVALID_MODEL_CASES = [
    pytest.param('"@missing"', "model-invalid", "@missing", id="missing-alias"),
    pytest.param("xlarge", "model-invalid", "@xlarge", id="unprefixed-alias"),
    pytest.param(
        '"claude/opus high"', "model-whitespace", "whitespace", id="whitespace"
    ),
    pytest.param("opus@turbo", "model-invalid", "turbo", id="bad-effort"),
    pytest.param("cluade/opus", "model-invalid", "claude/opus", id="provider-typo"),
    pytest.param(
        '"claude/opus@xhigh || codex/gpt-6.3-astra@xhigh"',
        "model-selector-unsupported",
        "selector",
        id="inline-selector",
    ),
]


@pytest.mark.parametrize(
    ("raw_model", "expected_code", "expected_substring"),
    INVALID_MODEL_CASES,
)
@pytest.mark.parametrize("in_agent", [False, True], ids=["human", "agent"])
def test_validate_and_propose_reject_invalid_tale_models(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    raw_model: str,
    expected_code: str,
    expected_substring: str,
    in_agent: bool,
) -> None:
    content = _tale_with_model(raw_model)
    plan_file = tmp_path / "bad_tale.md"
    plan_file.write_text(content, encoding="utf-8")
    monkeypatch.setattr(
        "sase.sdd.plan_decisions.in_agent_context",
        lambda: in_agent,
    )

    assert _invoke_validate([str(plan_file), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    model_diags = [d for d in payload["diagnostics"] if d["field_path"] == "model"]
    assert len(model_diags) == 1
    assert model_diags[0]["code"] == expected_code
    assert model_diags[0]["line"] == 6
    assert expected_substring in model_diags[0]["message"]

    assert _invoke_validate([str(plan_file)]) == 1
    captured = capsys.readouterr()
    assert f"[{expected_code}]" in (captured.out + captured.err)

    propose_result = validate_plan_text(content, "tale", "")
    assert not propose_result.ok
    assert propose_result.plan is None
    assert any(
        d.code == expected_code and d.field_path == "model"
        for d in propose_result.diagnostics
    )


@pytest.mark.parametrize(
    ("raw_model", "expected_code", "expected_substring"),
    INVALID_MODEL_CASES,
)
def test_validate_and_propose_reject_invalid_epic_phase_models(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    raw_model: str,
    expected_code: str,
    expected_substring: str,
) -> None:
    content = _epic_with_phase_model(raw_model)
    plan_file = tmp_path / "bad_epic.md"
    plan_file.write_text(content, encoding="utf-8")

    assert _invoke_validate([str(plan_file), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    phase_diags = [
        d for d in payload["diagnostics"] if d["field_path"] == "phases[0].model"
    ]
    assert len(phase_diags) == 1
    assert phase_diags[0]["code"] == expected_code
    assert phase_diags[0]["line"] == 11
    assert expected_substring in phase_diags[0]["message"]

    propose_result = validate_plan_text(content, "epic", "")
    assert not propose_result.ok
    assert propose_result.plan is None
    assert any(
        d.code == expected_code and d.field_path == "phases[0].model"
        for d in propose_result.diagnostics
    )


@pytest.mark.parametrize(
    "raw_model",
    ["claude/opus@xhigh", '"@xlarge"', '"@xlarge@high"'],
)
def test_validate_and_propose_accept_valid_models_without_advancing_cursor(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    raw_model: str,
) -> None:
    tale_content = _tale_with_model(raw_model)
    tale_file = tmp_path / "valid_tale.md"
    tale_file.write_text(tale_content, encoding="utf-8")
    epic_content = _epic_with_phase_model(raw_model)
    epic_file = tmp_path / "valid_epic.md"
    epic_file.write_text(epic_content, encoding="utf-8")

    before = (
        rotation_state_path().read_text(encoding="utf-8")
        if rotation_state_path().exists()
        else None
    )

    assert _invoke_validate([str(tale_file), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert _invoke_validate([str(epic_file), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert validate_plan_text(tale_content, "tale", "").ok
    assert validate_plan_text(epic_content, "epic", "").ok

    after = (
        rotation_state_path().read_text(encoding="utf-8")
        if rotation_state_path().exists()
        else None
    )
    assert after == before


def test_validate_and_propose_aggregate_model_and_decision_host_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    content = """---
tier: tale
title: Decision plus bad model
goal: Verify one-pass diagnostics
size: medium
model: "@missing"
decisions:
  keep_flag:
    ask: Keep the flag?
    default: true
    memory:
      - sase_sizes.md
    requested: "This quote does not appear in human text"
---
# Plan

> [!decision] keep_flag = yes
> Keep it.

> [!decision] keep_flag = no
> Drop it.
"""
    plan_file = tmp_path / "both_errors.md"
    plan_file.write_text(content, encoding="utf-8")
    monkeypatch.setattr("sase.sdd.plan_decisions.in_agent_context", lambda: True)
    monkeypatch.setattr(
        "sase.sdd.plan_decisions.artifacts_dir_from_env", lambda: str(tmp_path)
    )
    monkeypatch.setattr(
        "sase.sdd.plan_decisions_host._human_texts_for", lambda _dir: []
    )
    monkeypatch.setattr(
        "sase.sdd.plan_decisions_host._build_host_facts",
        lambda _val, _dir="": {"keep_flag": {"requested_verified": False}},
    )

    assert _invoke_validate([str(plan_file), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    codes = {d["code"] for d in payload["diagnostics"]}
    assert "model-invalid" in codes
    assert "decision-requested-unverified" in codes

    propose_result = validate_plan_text(content, "tale", str(tmp_path))
    assert not propose_result.ok
    assert propose_result.plan is None
    propose_codes = {d.code for d in propose_result.diagnostics}
    assert "model-invalid" in propose_codes
    assert "decision-requested-unverified" in propose_codes


def test_live_gate_preflight_blocks_invalid_model_before_acceptance(
    gate_home: Path,
) -> None:
    plan = write_plan(gate_home, "bad-gate.md", _tale_with_model('"@missing"'))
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
    plan = write_plan(gate_home, "worker-gate.md", _tale_with_model('"@missing"'))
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
    plan = write_plan(gate_home, "rescue-gate.md", _tale_with_model('"@missing"'))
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


def test_live_gate_dry_run_matches_preflight_and_handles_cross_tier(
    gate_home: Path,
) -> None:
    bad_tale = write_plan(gate_home, "bad-dry.md", _tale_with_model('"@missing"'))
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

    # Cross-tier epic->tale dry-run ignores epic's top-level land model:
    epic_plan = write_plan(
        gate_home, "epic-dry.md", _epic_with_land_model('"@missing"')
    )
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


def test_direct_approval_refuses_invalid_model_and_allows_rescues(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = tmp_path / "bad_direct.md"
    plan.write_text(_tale_with_model('"@missing"'), encoding="utf-8")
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
    plan.write_text(_tale_with_model('"@missing"'), encoding="utf-8")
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
    plan.write_text(_epic_with_land_model('"@missing"'), encoding="utf-8")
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


def test_archived_committed_plan_validation_skips_live_catalog_model_checks() -> None:
    historical_plan = VALID_EPIC_PLAN.replace(
        "title: Approved implementation\n",
        "title: Approved implementation\nmodel: codex/gpt-5.6-sol\n",
    )
    issues = inspect_committed_plan(
        historical_plan,
        tier="epic",
        path="plans/202608/simplify_ci_watch.md",
        yyyymm="202608",
    )
    assert issues == ()
    validate_plan_for_commit(
        historical_plan,
        tier="epic",
        path="plans/202608/simplify_ci_watch.md",
        yyyymm="202608",
    )

    # Even a model that fails live catalog checks must not fail archived-mode validation:
    uncatalogued = _tale_with_model('"@missing"')
    assert validate_plan(uncatalogued, "tale", mode="archived").ok
    assert (
        inspect_committed_plan(
            uncatalogued,
            tier="tale",
            path="plans/202608/historical.md",
            yyyymm="202608",
        )
        == ()
    )
