"""Shared plan-display loading, path wrapping, and logical-text tests."""

from __future__ import annotations

from pathlib import Path

from rich.cells import cell_len

from sase.ace.tui.widgets.prompt_panel._agent_plan_section import ResponsivePlanSection
from sase.sdd.plan_display import (
    PLAN_FIELD_LABEL_WIDTH,
    PlanDisplay,
    PlanDisplayPhase,
    load_plan_display,
    plan_logical_text,
    render_plan_lines,
)
from tests.plan_validation_helpers import VALID_EPIC_PLAN, VALID_TALE_PLAN


def test_shared_loader_normalizes_valid_tale_and_reports_missing(
    tmp_path: Path,
) -> None:
    tale = tmp_path / "tale.md"
    tale.write_text(
        VALID_TALE_PLAN.replace(
            "Approved implementation",
            "Approved   implementation",
        ).replace(
            "Deliver the approved implementation",
            "Deliver   the\n  approved implementation",
        ),
        encoding="utf-8",
    )

    loaded = load_plan_display(tale, display_path="plans/tale.md")
    missing = load_plan_display(tmp_path / "missing.md")

    assert loaded.validation_ok
    assert loaded.title == "Approved implementation"
    assert loaded.goal == "Deliver the approved implementation"
    assert loaded.authored_tier == "tale"
    assert loaded.size == "small"
    assert not loaded.size_defaulted
    assert loaded.phase_availability == "not-applicable"
    assert loaded.display_path == "plans/tale.md"
    assert not missing.validation_ok
    assert not missing.exists
    assert not missing.readable


def test_shared_loader_converts_epic_phases_and_renderer_matches_tui_logical_text(
    tmp_path: Path,
) -> None:
    epic = tmp_path / "epic.md"
    epic.write_text(VALID_EPIC_PLAN, encoding="utf-8")

    loaded = load_plan_display(epic, display_path="plans/epic.md")
    shared = plan_logical_text(loaded)
    tui = ResponsivePlanSection(loaded).logical_text

    assert loaded.validation_ok
    assert loaded.phase_availability == "available"
    assert [phase.id for phase in loaded.phases] == ["implementation"]
    assert shared.plain == tui.plain
    assert shared.spans == tui.spans
    lines = render_plan_lines(loaded, width=32)
    assert all(cell_len(line.plain) <= 32 for line in lines)


def test_shared_renderer_starts_fitting_basename_on_continuation_line(
    tmp_path: Path,
) -> None:
    plan = tmp_path / "absolute.md"
    plan.write_text(VALID_TALE_PLAN, encoding="utf-8")
    display_path = "/var/lib/sase/workspaces/very/long/checkout/absolute.md"
    loaded = load_plan_display(plan, display_path=display_path)

    width = 32
    lines = render_plan_lines(loaded, width=width)
    path_index = next(
        index for index, line in enumerate(lines) if line.plain.startswith("   Path: ")
    )
    path_fragments = [
        line.plain[PLAN_FIELD_LABEL_WIDTH:] for line in lines[path_index:]
    ]

    assert "".join(path_fragments) == display_path
    assert path_fragments[-1] == plan.name
    assert all(cell_len(line.plain) <= width for line in lines)


def test_shared_renderer_folds_overlong_basename_without_loss(
    tmp_path: Path,
) -> None:
    plan = tmp_path / "plan.md"
    plan.write_text(VALID_TALE_PLAN, encoding="utf-8")
    basename = "absolute_plan_filename_that_exceeds_the_width.md"
    display_path = f"/var/lib/sase/{basename}"
    loaded = load_plan_display(plan, display_path=display_path)

    width = 24
    lines = render_plan_lines(loaded, width=width)
    path_index = next(
        index for index, line in enumerate(lines) if line.plain.startswith("   Path: ")
    )
    path_fragments = [
        line.plain[PLAN_FIELD_LABEL_WIDTH:] for line in lines[path_index:]
    ]

    assert "".join(path_fragments) == display_path
    assert all(cell_len(line.plain) <= width for line in lines)


def test_plan_logical_text_appends_trailing_newline_after_decisions() -> None:
    summary = PlanDisplay(
        title="Tale",
        goal="Keep decisions on their own line.",
        authored_tier="tale",
        effective_tier="tale",
        actual_path="/tmp/tale.md",
        display_path="plan:202612/tale.md",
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
                description="Foundational work.",
                size="small",
                model=None,
            ),
        ),
        validation_ok=True,
        size="medium",
    )
    sheet = {
        "rows": [
            {
                "id": "size",
                "kind": "choice",
                "value": "medium",
                "choices": [{"key": "small"}, {"key": "medium"}],
            }
        ]
    }

    logical = plan_logical_text(
        summary, sheet=sheet, decided_by="reviewer", decided_via="tui"
    )

    assert "size = medium" in logical.plain
    assert logical.plain.endswith("\n")
    size_at = logical.plain.index("size = medium")
    core_at = logical.plain.index("Core architecture")
    assert "\n" in logical.plain[size_at:core_at]
