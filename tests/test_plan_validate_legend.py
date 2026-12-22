"""Validation facade coverage for legend plans."""

from __future__ import annotations

from sase.sdd.plan_validate import (
    PlanDiagnosticSeverity,
    plan_frontmatter_schema,
    validate_plan,
)
from tests.plan_validation_helpers import VALID_LEGEND_PLAN


def test_facade_rehydrates_valid_legend_research_and_mixed_phases() -> None:
    result = validate_plan(VALID_LEGEND_PLAN, "legend")

    assert result.ok
    assert result.schema_version == 3
    assert result.diagnostics == ()
    assert result.plan is not None
    assert result.plan.tier == "legend"
    assert result.plan.research == ("research:202612/program_research.md",)
    assert [phase.id for phase in result.plan.phases] == ["core", "surface", "polish"]
    assert [phase.size for phase in result.plan.phases] == [
        "xlarge",
        "xlarge",
        "small",
    ]
    schema_names = [field.name for field in plan_frontmatter_schema("legend")]
    assert "research" in schema_names
    research_field = next(
        field for field in plan_frontmatter_schema("legend") if field.name == "research"
    )
    assert research_field.required is True
    description_field = next(
        field
        for field in plan_frontmatter_schema("legend")
        if field.name == "phases[].description"
    )
    assert description_field.required is True


def test_facade_rehydrates_legend_list_research() -> None:
    content = VALID_LEGEND_PLAN.replace(
        "research: research:202612/program_research.md\n",
        "research:\n  - research:202612/program_research.md\n"
        "  - docs/research/overview.md\n",
    )

    result = validate_plan(content, "legend")

    assert result.ok
    assert result.plan is not None
    assert result.plan.research == (
        "research:202612/program_research.md",
        "docs/research/overview.md",
    )


def test_facade_rejects_legend_url_research() -> None:
    content = VALID_LEGEND_PLAN.replace(
        "research: research:202612/program_research.md\n",
        "research: https://example.com/report\n",
    )

    result = validate_plan(content, "legend")

    assert not result.ok
    assert [diagnostic.code for diagnostic in result.diagnostics] == [
        "research-url-not-allowed"
    ]


def test_facade_errors_when_legend_has_too_few_xlarge_phases() -> None:
    content = VALID_LEGEND_PLAN.replace(
        "    size: xlarge\n  - id: polish",
        "    size: large\n  - id: polish",
    )

    authoring = validate_plan(content, "legend")
    launch = validate_plan(content, "legend", mode="launch")

    assert not authoring.ok
    assert [diagnostic.code for diagnostic in authoring.diagnostics] == [
        "legend-too-few-xlarge-phases"
    ]
    assert launch.ok
    assert [diagnostic.code for diagnostic in launch.diagnostics] == [
        "legend-too-few-xlarge-phases"
    ]
    assert launch.diagnostics[0].severity is PlanDiagnosticSeverity.WARNING


def test_facade_requires_legend_phase_descriptions() -> None:
    content = VALID_LEGEND_PLAN.replace(
        "    description: Polish section cleans up docs and checks.\n",
        "",
    )

    result = validate_plan(content, "legend")

    assert not result.ok
    assert [diagnostic.code for diagnostic in result.diagnostics] == [
        "legend-phase-description-missing"
    ]
