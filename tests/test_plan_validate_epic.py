"""Validation facade coverage for epic plans and their phases."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.sdd.plan_decisions_wire import validated_to_wire_dict
from sase.sdd.plan_validate import (
    PlanDiagnosticSeverity,
    plan_frontmatter_schema,
    validate_plan,
    validate_plan_file,
)
from tests._plan_validate_helpers import (
    MALFORMED_HEADER_EPIC,
    VALID_EPIC,
    VALID_TALE,
)


def test_facade_rehydrates_normalized_epic_phases() -> None:
    descriptionless_epic = VALID_EPIC.replace(
        '    description: "cli: wire the validator into the command."\n',
        "",
    )
    result = validate_plan(descriptionless_epic, "epic")

    assert result.ok
    assert result.plan is not None
    assert result.plan.title == "Strict plan validation"
    assert result.plan.parent_bead == "sase-parent.2"
    assert [phase.id for phase in result.plan.phases] == ["core", "cli"]
    assert [phase.size for phase in result.plan.phases] == ["medium", "large"]
    assert result.plan.phases[1].depends_on == ("core",)
    assert result.plan.phases[1].description is None


def test_facade_rehydrates_the_phase_and_tale_commit_opt_out() -> None:
    opted_out_epic = VALID_EPIC.replace(
        "    size: large\n",
        "    size: medium\n    expect_commit: false\n",
    )
    epic = validate_plan(opted_out_epic, "epic")
    assert epic.ok
    assert epic.plan is not None
    assert [phase.expect_commit for phase in epic.plan.phases] == [True, False]
    assert epic.plan.expect_commit is True
    wire = validated_to_wire_dict(epic.plan)
    assert "expect_commit" not in wire
    assert "expect_commit" not in wire["phases"][0]
    assert wire["phases"][1]["expect_commit"] is False

    tale = validate_plan(
        VALID_TALE.replace("size: small\n", "size: small\nexpect_commit: false\n"),
        "tale",
    )
    assert tale.ok
    assert tale.plan is not None
    assert tale.plan.expect_commit is False
    assert validated_to_wire_dict(tale.plan)["expect_commit"] is False

    default = validate_plan(VALID_EPIC, "epic")
    assert default.plan is not None
    assert all(phase.expect_commit for phase in default.plan.phases)

    invalid = validate_plan(
        VALID_EPIC.replace(
            "    size: large\n", "    size: large\n    expect_commit: 'no'\n"
        ),
        "epic",
    )
    assert not invalid.ok
    errors = [diagnostic for diagnostic in invalid.diagnostics if diagnostic.is_error]
    assert [(error.code, error.field_path) for error in errors] == [
        ("expect-commit-invalid", "phases[1].expect_commit")
    ]

    epic_fields = {field.name: field for field in plan_frontmatter_schema("epic")}
    phase_field = epic_fields["phases[].expect_commit"]
    assert phase_field.field_type == "boolean (default true)"
    assert phase_field.required is False
    assert "NO_COMMIT_REASON" in phase_field.description
    assert "xsmall`, `small`, and `medium` phases" in phase_field.description
    assert "`large` and `xlarge` phases launch with `#plan`" in phase_field.description
    assert "expect_commit" not in epic_fields


@pytest.mark.parametrize("size", ["large", "xlarge"])
def test_facade_warns_when_planning_phase_sets_expect_commit(size: str) -> None:
    content = VALID_EPIC.replace(
        "    size: large\n",
        f"    size: {size}\n    expect_commit: false\n",
    )

    for mode in ("authoring", "launch", "archived"):
        result = validate_plan(content, "epic", mode=mode)
        assert result.ok
        ignored = [
            diagnostic
            for diagnostic in result.diagnostics
            if diagnostic.code == "phase-expect-commit-ignored"
        ]
        assert len(ignored) == 1
        assert ignored[0].field_path == "phases[1].expect_commit"
        assert ignored[0].severity.value == "warning"


def test_facade_surfaces_proposed_by() -> None:
    without = validate_plan(VALID_EPIC, "epic")
    assert without.ok
    assert without.plan is not None
    assert without.plan.proposed_by is None

    proposed = VALID_EPIC.replace(
        "parent_bead: sase-parent.2\n",
        "parent_bead: sase-parent.2\nproposed_by: bbugyi200.athena.q8--plan\n",
    )
    result = validate_plan(proposed, "epic")

    assert result.ok
    assert result.plan is not None
    assert result.plan.proposed_by == "bbugyi200.athena.q8--plan"


def test_facade_accepts_explicit_models_for_every_phase_size() -> None:
    explicit = VALID_EPIC.replace(
        "    size: medium\n",
        "    size: small\n    model: claude/sonnet\n",
    ).replace(
        "    size: large\n",
        '    size: medium\n    model: "@medium"\n'
        "  - id: verify\n"
        "    title: Verify rollout\n"
        "    depends_on: [cli]\n"
        "    size: large\n"
        "    model: codex/gpt-6.2-sol\n",
    )

    result = validate_plan(explicit, "epic")

    assert result.ok
    assert result.plan is not None
    assert [phase.size for phase in result.plan.phases] == [
        "small",
        "medium",
        "large",
    ]
    assert [phase.model for phase in result.plan.phases] == [
        "claude/sonnet",
        "@medium",
        "codex/gpt-6.2-sol",
    ]


def test_file_facade_supports_authoring_and_legacy_launch_modes(
    tmp_path: Path,
) -> None:
    legacy = tmp_path / "legacy.md"
    legacy.write_text(
        VALID_EPIC.replace("    size: medium\n", "").replace("    size: large\n", ""),
        encoding="utf-8",
    )

    authoring = validate_plan_file(legacy, "epic")
    launch = validate_plan_file(legacy, "epic", mode="launch")

    assert not authoring.ok
    assert [diagnostic.code for diagnostic in authoring.diagnostics] == [
        "phase-size-missing",
        "phase-size-missing",
    ]
    assert launch.ok
    assert [diagnostic.severity for diagnostic in launch.diagnostics] == [
        PlanDiagnosticSeverity.WARNING,
        PlanDiagnosticSeverity.WARNING,
    ]
    assert launch.plan is not None
    assert [phase.size for phase in launch.plan.phases] == ["small", "small"]


def test_facade_reports_header_invalid_as_error() -> None:
    result = validate_plan(MALFORMED_HEADER_EPIC, "epic")

    assert not result.ok
    assert result.plan is None
    header_diagnostics = [d for d in result.diagnostics if d.code == "header-invalid"]
    assert len(header_diagnostics) == 1
    diagnostic = header_diagnostics[0]
    assert diagnostic.severity is PlanDiagnosticSeverity.ERROR
    assert diagnostic.is_error
    assert diagnostic.field_path == ""
    assert diagnostic.line == 19
    assert "trailing text in PARENT plan header section" in diagnostic.message
