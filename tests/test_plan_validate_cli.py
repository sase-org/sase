"""Parser, output, and explanation coverage for ``sase plan validate``."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.main import plan_command_handler
from sase.main.plan_explain import (
    EPIC_PLAN_EXPLANATION,
    LEGEND_PLAN_EXPLANATION,
    TALE_PLAN_EXPLANATION,
)
from sase.main.plan_validate_handler import handle_plan_validate_command
from tests._plan_validate_helpers import (
    MALFORMED_HEADER_EPIC,
    VALID_EPIC,
    VALID_TALE,
)
from tests.main.parser_cli_helpers import parse_sase_args
from tests.plan_validation_helpers import VALID_LEGEND_PLAN


def _parse(argv: list[str]) -> argparse.Namespace:
    return parse_sase_args(argv)


def _invoke(argv: list[str]) -> int:
    args = _parse(["plan", "validate", *argv])
    with pytest.raises(SystemExit) as excinfo:
        handle_plan_validate_command(args)
    return int(excinfo.value.code)


def test_explain_teaches_the_commit_opt_out_for_both_tiers() -> None:
    for explanation in (TALE_PLAN_EXPLANATION, EPIC_PLAN_EXPLANATION):
        assert "`expect_commit: false`" in explanation
        assert "runs commands" in explanation
        assert "verifies state" in explanation
        assert "NO_COMMIT_REASON" in explanation
    assert "say why in the plan body" in TALE_PLAN_EXPLANATION
    assert "say why in its\n`description`" in EPIC_PLAN_EXPLANATION
    assert "Every `xsmall`, `small`, and `medium` phase agent" in EPIC_PLAN_EXPLANATION
    assert "`large` and `xlarge` phases launch with" in EPIC_PLAN_EXPLANATION


def test_explain_teaches_legend_tier() -> None:
    assert "tier: legend" in LEGEND_PLAN_EXPLANATION
    assert "`research`:" in LEGEND_PLAN_EXPLANATION
    assert "sase artifact read" in LEGEND_PLAN_EXPLANATION
    assert "at least 2 phases declaring `size: xlarge`" in LEGEND_PLAN_EXPLANATION
    assert "description` starting\n  with `<id>: `" in LEGEND_PLAN_EXPLANATION
    assert "human review" in LEGEND_PLAN_EXPLANATION


def test_explain_teaches_tale_model_routing() -> None:
    assert "size: xsmall | small | medium" in TALE_PLAN_EXPLANATION
    assert "keep `size: xsmall | small | medium`" in TALE_PLAN_EXPLANATION
    assert "set top-level `model:`" in TALE_PLAN_EXPLANATION
    assert "Never copy the planner's own model" in TALE_PLAN_EXPLANATION
    assert "not inline `|` / `||` selectors" in TALE_PLAN_EXPLANATION


def test_parser_auto_detects_tier_and_rejects_removed_tier(
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = _parse(["plan", "validate", "plan.md"])

    assert args.plan_subcommand == "validate"
    assert args.plan_file == "plan.md"
    assert args.tier is None

    with pytest.raises(SystemExit) as excinfo:
        _parse(["plan", "validate", "plan.md", "-t", "tale"])

    assert excinfo.value.code == 2
    assert "unrecognized arguments: -t tale" in capsys.readouterr().err


def test_parser_accepts_all_validate_options() -> None:
    args = _parse(["plan", "validate", "plan.md", "--explain", "--json", "--quiet"])

    assert args.plan_subcommand == "validate"
    assert args.plan_file == "plan.md"
    assert args.explain is True
    assert args.json is True
    assert args.quiet is True

    short_args = _parse(["plan", "validate", "plan.md", "-e"])
    assert short_args.explain is True


def test_validate_help_describes_authored_tier_and_sorted_options(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        _parse(["plan", "validate", "--help"])

    assert excinfo.value.code == 0
    help_text = capsys.readouterr().out
    assert "selected by its `tier:` property" in help_text
    assert "--tier" not in help_text
    assert help_text.index("--explain") < help_text.index("--json")
    assert help_text.index("--json") < help_text.index("--quiet")


def test_plan_command_dispatches_validate() -> None:
    args = argparse.Namespace(plan_subcommand="validate")

    with (
        patch.object(
            plan_command_handler,
            "handle_plan_validate_command",
            side_effect=SystemExit(1),
        ) as validate_mock,
        pytest.raises(SystemExit) as excinfo,
    ):
        plan_command_handler.handle_plan_command(args)

    assert excinfo.value.code == 1
    validate_mock.assert_called_once_with(args)


def test_valid_human_output_and_quiet_mode(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = tmp_path / "tale.md"
    plan.write_text(VALID_TALE, encoding="utf-8")

    assert _invoke([str(plan)]) == 0
    captured = capsys.readouterr()
    assert "Validation passed" in captured.out
    assert " ".join(captured.out.split()).endswith("is a valid tale plan (0 warnings).")
    assert captured.err == ""

    assert _invoke([str(plan), "--quiet"]) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""

    assert _invoke([str(plan), "--explain", "--quiet"]) == 0
    captured = capsys.readouterr()
    assert captured.out == f"{TALE_PLAN_EXPLANATION}\n"
    assert captured.err == ""


def test_plan_validate_rejects_legacy_sizeless_tale_in_authoring_mode(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = tmp_path / "legacy-tale.md"
    plan.write_text(VALID_TALE.replace("size: small\n", ""), encoding="utf-8")

    assert _invoke([str(plan)]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"{plan}:1: error [tale-size-missing]" in captured.err
    assert "Expected tale frontmatter schema" in captured.err


def test_valid_epic_and_json_quiet_mode(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = tmp_path / "epic.md"
    plan.write_text(VALID_EPIC, encoding="utf-8")

    assert _invoke([str(plan), "--json", "--quiet"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["tier"] == "epic"
    assert payload["diagnostics"] == []


@pytest.mark.parametrize(
    ("content", "explanation", "valid"),
    [
        (VALID_TALE, TALE_PLAN_EXPLANATION, True),
        (VALID_TALE, TALE_PLAN_EXPLANATION, False),
        (VALID_EPIC, EPIC_PLAN_EXPLANATION, True),
        (VALID_EPIC, EPIC_PLAN_EXPLANATION, False),
    ],
)
def test_explain_precedes_human_results_for_both_tiers_on_success_and_failure(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    content: str,
    explanation: str,
    valid: bool,
) -> None:
    plan = tmp_path / "plan.md"
    if not valid:
        content = content.replace(
            "title: Strict plan validation",
            "title: [not, text]",
        )
    plan.write_text(content, encoding="utf-8")

    assert _invoke([str(plan), "--explain"]) == (0 if valid else 1)
    captured = capsys.readouterr()
    rendered = captured.out if valid else captured.err
    assert rendered.startswith(f"{explanation}\n\n")
    assert rendered.index("Validation passed" if valid else "Validation failed") > len(
        explanation
    )


def test_json_explain_adds_explanation_without_changing_base_envelope(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = tmp_path / "epic.md"
    plan.write_text(VALID_EPIC, encoding="utf-8")

    assert _invoke([str(plan), "--json", "--explain"]) == 0
    explained = json.loads(capsys.readouterr().out)
    assert explained["explanation"] == EPIC_PLAN_EXPLANATION

    assert _invoke([str(plan), "--json"]) == 0
    base = json.loads(capsys.readouterr().out)
    assert "explanation" not in base
    assert set(explained) == {*base, "explanation"}


def test_epic_failure_renders_size_parent_schema_and_minimal_example(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = tmp_path / "epic.md"
    plan.write_text(
        VALID_EPIC.replace("    size: medium", "    size: enormous"),
        encoding="utf-8",
    )

    assert _invoke([str(plan), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    fields = {field["name"]: field for field in payload["expected_schema"]["fields"]}
    assert fields["phases[].size"]["type"] == "xsmall | small | medium | large | xlarge"
    assert fields["phases[].size"]["required"] is True
    assert fields["phases[].size"]["example"] == "small"
    assert "sase/memory/sase_sizes.md" in fields["phases[].size"]["description"]
    assert fields["parent_bead"]["required"] is False
    assert fields["parent_bead"]["example"] == "sase-7z.1"
    assert "  size: small" in payload["expected_schema"]["example"]


def test_failure_human_output_is_location_bearing_and_self_teaching(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = tmp_path / "invalid.md"
    plan.write_text(
        VALID_TALE.replace(
            "title: Strict plan validation",
            "title: [not, text]",
        ),
        encoding="utf-8",
    )

    assert _invoke([str(plan)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"{plan}:3: error [type-mismatch]" in captured.err
    assert "Expected tale frontmatter schema" in captured.err
    assert "Minimal valid tale plan" in captured.err
    assert "title: Ship the requested capability" in captured.err
    assert "goal: The requested capability works end to end." in captured.err
    assert "Validation failed" in captured.err


def test_cli_rejects_malformed_header_block_with_location_bearing_diagnostic(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = tmp_path / "epic.md"
    plan.write_text(MALFORMED_HEADER_EPIC, encoding="utf-8")

    assert _invoke([str(plan), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    header_diagnostics = [
        d for d in payload["diagnostics"] if d["code"] == "header-invalid"
    ]
    assert len(header_diagnostics) == 1
    assert header_diagnostics[0]["line"] == 19

    assert _invoke([str(plan)]) == 1
    captured = capsys.readouterr()
    assert f"{plan}:19: error [header-invalid]" in captured.err
    assert "SASE owns the plan header block" in captured.err


def test_failure_json_envelope_has_core_parity(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = tmp_path / "invalid.md"
    plan.write_text(
        VALID_TALE.replace(
            "title: Strict plan validation",
            "title: [not, text]",
        ),
        encoding="utf-8",
    )

    assert _invoke([str(plan), "--json"]) == 1
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert set(payload) == {
        "schema_version",
        "ok",
        "tier",
        "path",
        "diagnostics",
        "expected_schema",
    }
    assert payload["schema_version"] == 3
    assert payload["ok"] is False
    assert payload["path"] == str(plan)
    title_error = next(
        diagnostic
        for diagnostic in payload["diagnostics"]
        if diagnostic["field_path"] == "title"
    )
    assert title_error["severity"] == "error"
    assert title_error["code"] == "type-mismatch"
    assert title_error["line"] == 3
    assert payload["expected_schema"]["fields"][0]["type"] == "tale | epic | legend"
    assert "field_type" not in payload["expected_schema"]["fields"][0]
    tale_fields = {
        field["name"]: field for field in payload["expected_schema"]["fields"]
    }
    assert tale_fields["size"]["type"] == "xsmall | small | medium"
    assert "sase/memory/sase_sizes.md" in tale_fields["size"]["description"]
    assert payload["expected_schema"]["example"].startswith("---\ntier: tale")
    assert (
        "title: Ship the requested capability" in payload["expected_schema"]["example"]
    )
    assert "size: small" in payload["expected_schema"]["example"]


def test_explain_precedes_human_results_for_legend_and_json_explain(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = tmp_path / "legend.md"
    plan.write_text(VALID_LEGEND_PLAN, encoding="utf-8")

    assert _invoke([str(plan), "--explain"]) == 0
    captured = capsys.readouterr()
    assert captured.out.startswith(f"{LEGEND_PLAN_EXPLANATION}\n\n")
    assert "Validation passed" in captured.out

    assert _invoke([str(plan), "--json", "--explain"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["tier"] == "legend"
    assert payload["explanation"] == LEGEND_PLAN_EXPLANATION


@pytest.mark.parametrize("explanation", [TALE_PLAN_EXPLANATION, EPIC_PLAN_EXPLANATION])
def test_explain_shows_a_research_entry_and_a_good_reason(explanation: str) -> None:
    assert "research:\n  - ref: research:202612/" in explanation
    assert "\n    why: Sets " in explanation
    assert '"Lead research report" is not' in explanation
    assert "Leave the field out" in explanation
