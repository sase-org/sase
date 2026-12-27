"""Single-field values for human-readable bead detail rendering."""

from __future__ import annotations

from pathlib import Path

from sase.bead.cli_detail_style import DetailPalette
from sase.bead.model import BeadTier, Issue, IssueType
from sase.phase_size_presentation import (
    PHASE_SIZE_DEFAULT_MARKER,
    phase_size_cli_style,
)
from sase.task_type_presentation import task_type_presentation
from sase.task_types import issue_task_type_slug


def lineage_kind(issue: Issue) -> str:
    if issue.issue_type is not IssueType.PLAN:
        return issue.issue_type.value
    return "epic" if issue.tier == BeadTier.EPIC else "plan"


def _phase_size_display(issue: Issue) -> tuple[str, bool]:
    return (issue.size.value, False) if issue.size else ("small", True)


def phase_size_field(issue: Issue, palette: DetailPalette) -> str:
    value, defaulted = _phase_size_display(issue)
    field = palette.accent(value, phase_size_cli_style(value))
    if defaulted:
        field += f" {palette.placeholder(PHASE_SIZE_DEFAULT_MARKER)}"
    return field


def task_type_field(issue: Issue, palette: DetailPalette) -> str:
    presentation = task_type_presentation(issue.task_type)
    slug = issue_task_type_slug(issue.task_type)
    return palette.accent(f"{presentation.glyph} {slug}", presentation.cli_style)


def display_design_path(
    design: str,
    *,
    relativize: bool,
    plan_roots: tuple[Path, ...],
    cwd: Path | None = None,
) -> tuple[str, ...]:
    """Render the stable reference and where it currently resolves."""
    from sase.sdd.plan_ref_display import describe_design_reference

    return describe_design_reference(
        design,
        roots=plan_roots,
        cwd=Path.cwd() if cwd is None else cwd,
        relativize=relativize,
    ).lines
