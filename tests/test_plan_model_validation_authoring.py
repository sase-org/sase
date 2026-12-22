"""Plan model validation tests for validate, propose, and committed plans."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.llm_provider.load_balancing import rotation_state_path
from sase.main._plan_propose_validation import validate_plan_text
from sase.main.plan_validate_handler import handle_plan_validate_command
from sase.sdd.committed_plan_validation import (
    inspect_committed_plan,
    validate_plan_for_commit,
)
from sase.sdd.plan_validate import validate_plan
from tests._plan_approve_render_helpers import (
    no_color,  # noqa: F401 (registers the autouse fixture)
)
from tests._plan_model_validation_helpers import tale_with_model
from tests.main.parser_cli_helpers import parse_sase_args
from tests.plan_validation_helpers import VALID_EPIC_PLAN


def _epic_with_phase_model(model: str) -> str:
    return VALID_EPIC_PLAN.replace(
        "    size: small\n",
        f"    size: small\n    model: {model}\n",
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
    content = tale_with_model(raw_model)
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
    tale_content = tale_with_model(raw_model)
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
    uncatalogued = tale_with_model('"@missing"')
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
