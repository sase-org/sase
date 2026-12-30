"""Legend research row and phase glyph tests for the shared plan display."""

from __future__ import annotations

from pathlib import Path

from sase.sdd.plan_display import (
    COLOR_PLAN_SUBHEADER,
    PlanDisplay,
    PlanDisplayPhase,
    load_plan_display,
    plan_field_rows,
    plan_logical_text,
    render_plan_lines,
)
from sase.sdd.plan_research import PlanResearchEntry
from tests.plan_validation_helpers import VALID_LEGEND_PLAN


def test_shared_loader_rehydrates_legend_research_and_phases(tmp_path: Path) -> None:
    legend = tmp_path / "legend.md"
    legend.write_text(VALID_LEGEND_PLAN, encoding="utf-8")

    loaded = load_plan_display(legend, display_path="plans/legend.md")

    assert loaded.validation_ok
    assert loaded.authored_tier == "legend"
    assert loaded.phase_availability == "available"
    assert loaded.research == ("research:202612/program_research.md",)
    assert [phase.id for phase in loaded.phases] == ["core", "surface", "polish"]
    assert [phase.size for phase in loaded.phases] == ["xlarge", "xlarge", "small"]


def test_plan_field_rows_render_research_after_goal(tmp_path: Path) -> None:
    legend = tmp_path / "legend.md"
    legend.write_text(VALID_LEGEND_PLAN, encoding="utf-8")
    loaded = load_plan_display(legend, display_path="plans/legend.md")

    rows = plan_field_rows(loaded)

    assert [label for label, _value in rows] == [
        "  Title: ",
        "   Goal: ",
        "Research: ",
        "   Path: ",
    ]
    research_value = next(value for label, value in rows if label == "Research: ")
    assert research_value.plain == "research:202612/program_research.md"


def test_plan_field_rows_show_every_report_with_its_reason() -> None:
    summary = PlanDisplay(
        title="Legend",
        goal="Ship coordinated epics.",
        authored_tier="legend",
        effective_tier="legend",
        actual_path="/tmp/legend.md",
        display_path="plans/legend.md",
        committed=True,
        exists=True,
        readable=True,
        frontmatter_readable=True,
        phase_availability="available",
        phases=(),
        validation_ok=True,
        research_entries=(
            PlanResearchEntry("research:202612/program.md", "Sets the waves"),
            PlanResearchEntry("docs/research/notes.md", None),
            PlanResearchEntry(
                "research:202612/costs.md",
                "Caps the cost of one run at " + "ten agents " * 2,
            ),
        ),
    )

    rows = plan_field_rows(summary)
    research_value = next(value for label, value in rows if label == "Research: ")
    assert research_value.plain.splitlines()[:4] == [
        "research:202612/program.md",
        "Sets the waves",
        "docs/research/notes.md",
        "research:202612/costs.md",
    ]
    # "Research: " is one cell wider than the other labels. Values stay aligned.
    assert [line.plain.rstrip() for line in render_plan_lines(summary, width=50)] == [
        "▸ PLAN · legend · 0 phases",
        "   Title: Legend",
        "    Goal: Ship coordinated epics.",
        "Research: research:202612/program.md",
        "          Sets the waves",
        "          docs/research/notes.md",
        "          research:202612/costs.md",
        "          Caps the cost of one run at ten agents",
        "          ten agents",
        "    Path: plans/legend.md",
    ]
    assert "\n          Sets the waves\n" in plan_logical_text(summary).plain


def test_legend_xlarge_phases_use_star_glyph_and_support_uses_diamond() -> None:
    summary = PlanDisplay(
        title="Legend",
        goal="Ship coordinated epics.",
        authored_tier="legend",
        effective_tier="legend",
        actual_path="/tmp/legend.md",
        display_path="plans/legend.md",
        committed=True,
        exists=True,
        readable=True,
        frontmatter_readable=True,
        phase_availability="available",
        phases=(
            PlanDisplayPhase(
                id="core",
                title="Core architecture",
                depends_on=(),
                description="Foundational epic.",
                size="xlarge",
                model=None,
            ),
            PlanDisplayPhase(
                id="docs",
                title="Docs",
                depends_on=("core",),
                description="Support docs.",
                size="small",
                model=None,
            ),
        ),
        validation_ok=True,
    )

    logical = plan_logical_text(summary)
    assert "✵ Core architecture" in logical.plain
    assert "◆ Docs" in logical.plain
    star_span = next(
        span for span in logical.spans if logical.plain[span.start : span.end] == "✵ "
    )
    diamond_span = next(
        span for span in logical.spans if logical.plain[span.start : span.end] == "◆ "
    )
    assert str(star_span.style) == "bold #FF8700"
    assert str(diamond_span.style) == COLOR_PLAN_SUBHEADER
