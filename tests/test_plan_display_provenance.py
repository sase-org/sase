"""Plan-display provenance row tests."""

from __future__ import annotations

from pathlib import Path

from sase.ace.tui.widgets.prompt_panel._agent_plan_section import ResponsivePlanSection
from sase.sdd._plan_display_models import PlanProvenanceSection
from sase.sdd.plan_display import (
    PLAN_PROVENANCE_ENTRY_LIMIT,
    PlanDisplay,
    load_plan_display,
    plan_logical_text,
    render_plan_lines,
)
from sase.sdd.plan_header_block import PlanHeaderSectionKind
from tests._plan_display_helpers import PROVENANCE_HEADER, plan_with_header
from tests.plan_validation_helpers import VALID_TALE_PLAN


def test_provenance_rows_follow_fields_and_match_tui_section(
    tmp_path: Path,
) -> None:
    plan = tmp_path / "tale.md"
    plan.write_text(plan_with_header(PROVENANCE_HEADER), encoding="utf-8")

    loaded = load_plan_display(plan, display_path="plan:202607/tale.md")
    shared = plan_logical_text(loaded)
    tui = ResponsivePlanSection(loaded).logical_text
    rows = [line for line in shared.plain.splitlines() if line[:9].endswith(": ")]

    assert [section.kind.value for section in loaded.provenance] == [
        "PROMPT",
        "PARENT",
        "BEAD",
        "AGENTS",
        "COMMITS",
    ]
    assert [section.targets for section in loaded.provenance] == [
        ("prompts/tale.md",),
        ("https://example.invalid/plans/blob/main/202607/epic.md",),
        ("https://example.invalid/beads/blob/main/pages/sase-ai/sase-ai.8.md",),
        (
            "https://example.invalid/agents/blob/main/agents/"
            "user.host.sase-1a.1/README.md",
            None,
        ),
        (
            "https://example.invalid/repo/commit/"
            "1a67048fbac199943e9798dd65f8af8901b2986b",
        ),
    ]
    path_row_index = rows.index("   Path: plan:202607/tale.md")
    assert rows[path_row_index + 1 :] == [
        " Prompt: 202607/prompts/tale.md",
        " Parent: plan:202607/epic.md",
        "   Bead: sase-ai.8",
        " Agents: user.host.sase-1a.1, user.host.sase-1a.2",
        "Commits: 1a67048",
    ]
    wrapped_rows = [line.plain for line in render_plan_lines(loaded, width=76)]
    assert " Parent: plan:202607/epic.md" in wrapped_rows
    assert shared.plain == tui.plain
    assert shared.spans == tui.spans


def test_parent_provenance_normalization_is_idempotent_and_display_only() -> None:
    summary = PlanDisplay(
        title="Child tale",
        goal="Show parent provenance canonically.",
        authored_tier="tale",
        effective_tier="tale",
        actual_path="/tmp/child.md",
        display_path="plan:202608/child.md",
        committed=True,
        exists=True,
        readable=True,
        frontmatter_readable=True,
        phase_availability="not-applicable",
        phases=(),
        validation_ok=True,
        size="small",
        provenance=(
            PlanProvenanceSection(
                kind=PlanHeaderSectionKind.PARENT,
                entries=("plan:202608/parent.md",),
                targets=("202608/parent.md",),
            ),
            PlanProvenanceSection(
                kind=PlanHeaderSectionKind.PROMPT,
                entries=("202608/prompt.md",),
                targets=("prompts/202608/prompt.md",),
            ),
        ),
    )

    rows = plan_logical_text(summary).plain.splitlines()

    assert " Parent: plan:202608/parent.md" in rows
    assert " Prompt: 202608/prompt.md" in rows
    assert summary.provenance[0].entries == ("plan:202608/parent.md",)
    assert summary.provenance[0].targets == ("202608/parent.md",)


def test_provenance_rows_are_absent_without_a_header_block(tmp_path: Path) -> None:
    plan = tmp_path / "tale.md"
    plan.write_text(VALID_TALE_PLAN, encoding="utf-8")

    loaded = load_plan_display(plan, display_path="plan:202607/tale.md")

    assert loaded.provenance == ()
    assert "Agents: " not in plan_logical_text(loaded).plain


def test_provenance_row_summarizes_entries_beyond_the_display_limit(
    tmp_path: Path,
) -> None:
    agents = "\n".join(
        f"  - user.host.sase-1a.{index}"
        for index in range(1, PLAN_PROVENANCE_ENTRY_LIMIT + 3)
    )
    plan = tmp_path / "tale.md"
    plan.write_text(
        plan_with_header(f"- **AGENTS:**\n{agents}\n"),
        encoding="utf-8",
    )

    loaded = load_plan_display(plan, display_path="plan:202607/tale.md")
    agents_row = next(
        line
        for line in plan_logical_text(loaded).plain.splitlines()
        if line.startswith(" Agents: ")
    )

    assert agents_row.count(", ") == PLAN_PROVENANCE_ENTRY_LIMIT
    assert agents_row.endswith("+2 more")


def test_malformed_header_block_leaves_authored_metadata_visible(
    tmp_path: Path,
) -> None:
    plan = tmp_path / "tale.md"
    plan.write_text(
        plan_with_header(
            "- **PROMPT:** [202607/prompts/tale.md](prompts/tale.md)\n"
            "- **PROMPT:** [202607/prompts/other.md](prompts/other.md)\n"
        ),
        encoding="utf-8",
    )

    loaded = load_plan_display(plan, display_path="plan:202607/tale.md")

    # A malformed header block is a validation error (``header-invalid``), but
    # the plan's authored title and goal stay visible for display purposes.
    assert not loaded.validation_ok
    assert any(
        "header block is invalid" in diagnostic
        for diagnostic in loaded.validation_diagnostics
    )
    assert loaded.title == "Approved implementation"
    assert loaded.provenance == ()
