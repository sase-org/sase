"""Lineage, children, runs, and dependencies on the bead preview card."""

from __future__ import annotations

from rich.console import Group, RenderableType
from rich.table import Table
from rich.text import Text

from sase.ace.tui.models.bead_preview import BeadPreview
from sase.bead.model import BeadTier, Issue, IssueType
from sase.bead.run_presentation import (
    RUNS_SECTION_LABEL,
    WORKS_ON_LABEL,
    run_view,
    runs_total_label,
    works_on_close_label,
)
from sase.bead.runs import bead_runs, is_run_on
from sase.phase_size_presentation import phase_size_chip

from ._bead_preview_styles import (
    COLOR_LABEL,
    COLOR_MUTED,
    BeadCardPalette,
    is_closed,
    status_glyph,
)

_NUMBERED_CHILD_CAP = 9


def build_bead_related(
    preview: BeadPreview,
    *,
    palette: BeadCardPalette,
) -> RenderableType | None:
    """Build lineage, children, and dependency rows above the meta grid."""
    sections: list[RenderableType] = []
    lineage = _lineage_rows(preview.ancestors, palette=palette)
    if lineage:
        sections.extend(lineage)
    children_block = _children_block(
        preview.issue.id,
        preview.children,
        heading=_children_heading(preview.issue),
        palette=palette,
    )
    if children_block is not None:
        sections.append(children_block)
    works_on = _works_on_row(preview, palette=palette)
    if works_on is not None:
        sections.append(works_on)
    if preview.standing is not None:
        shown = preview.standing.runs
        total = runs_total_label(preview.standing.total, len(shown))
        sections.append(_runs_block(shown, f"{RUNS_SECTION_LABEL} · {total}"))
    elif runs := bead_runs(preview.issue.id, preview.depends_on):
        sections.append(_runs_block(runs))
    blocked = _dependency_block(
        "Blocked by",
        tuple(
            issue
            for issue in preview.depends_on
            if not is_run_on(issue, preview.issue.id)
        ),
        palette=palette,
    )
    if blocked is not None:
        sections.append(blocked)
    blocks = _dependency_block("Blocks", preview.blocks, palette=palette)
    if blocks is not None:
        sections.append(blocks)
    if not sections:
        return None
    return Group(*sections)


def _works_on_row(preview: BeadPreview, *, palette: BeadCardPalette) -> Text | None:
    works_on = preview.issue.works_on
    if works_on is None:
        return None
    text = Text()
    text.append(WORKS_ON_LABEL, style=COLOR_LABEL)
    text.append("  ")
    if preview.works_on_issue is None:
        text.append(f"? {works_on.bead_id}")
    else:
        text.append_text(_dependency_row(preview.works_on_issue, palette=palette))
    text.append(f" · {works_on_close_label(works_on)}")
    return text


def _runs_block(
    runs: tuple[Issue, ...], heading: str = RUNS_SECTION_LABEL
) -> RenderableType:
    rows: list[RenderableType] = [Text(heading, style=COLOR_LABEL)]
    for row in map(run_view, runs):
        text = Text()
        text.append(row.glyph, style=row.rich_color)
        text.append(f" {row.run_id}  ")
        text.append(row.state, style=row.rich_color)
        text.append(f"  {row.headline}")
        rows.append(text)
    return Group(*rows)


def numbered_child_count(children: tuple[Issue, ...]) -> int:
    """Return how many children have a 1-9 drill-down number."""
    return min(len(children), _NUMBERED_CHILD_CAP)


def children_are_phases(issue: Issue) -> bool:
    """Return whether the children heading is ``PHASES``."""
    return issue.issue_type == IssueType.PLAN


def _children_heading(issue: Issue) -> str:
    return "PHASES" if children_are_phases(issue) else "CHILDREN"


def _lineage_rows(
    ancestors: tuple[Issue | None, ...],
    *,
    palette: BeadCardPalette,
) -> list[Text]:
    rows: list[Text] = []
    for ancestor in ancestors:
        rows.append(_lineage_row(ancestor, palette=palette))
    return rows


def _lineage_row(ancestor: Issue | None, *, palette: BeadCardPalette) -> Text:
    text = Text()
    if ancestor is None:
        text.append("Parent", style=COLOR_LABEL)
        text.append("  ?")
        return text
    text.append(_lineage_label(ancestor), style=COLOR_LABEL)
    text.append("  ")
    glyph, color = status_glyph(ancestor, palette)
    text.append(glyph, style=color)
    text.append(" ")
    text.append(ancestor.id)
    title = (ancestor.title or "").strip()
    if title:
        text.append(" · ")
        text.append(title)
    return text


def _lineage_label(ancestor: Issue) -> str:
    if ancestor.issue_type == IssueType.PLAN:
        if ancestor.tier == BeadTier.EPIC:
            return "Epic"
        return "Plan"
    return "Parent"


def _children_block(
    parent_id: str,
    children: tuple[Issue, ...],
    *,
    heading: str,
    palette: BeadCardPalette,
) -> RenderableType | None:
    if not children:
        return None
    rows: list[RenderableType] = [Text(heading, style=COLOR_LABEL)]
    for index, child in enumerate(children, start=1):
        rows.append(
            _child_row(
                parent_id,
                child,
                index=index,
                palette=palette,
            )
        )
    return Group(*rows)


def _child_row(
    parent_id: str,
    child: Issue,
    *,
    index: int,
    palette: BeadCardPalette,
) -> RenderableType:
    closed = is_closed(child)
    dim = COLOR_MUTED if closed else ""
    left = Text()
    if index <= _NUMBERED_CHILD_CAP:
        left.append(f"{index} ", style=dim)
    else:
        left.append("  ", style=dim)
    glyph, color = status_glyph(child, palette)
    glyph_style = f"{color} {dim}".strip() if dim else color
    left.append(glyph, style=glyph_style)
    left.append(" ")
    left.append(_relative_child_id(parent_id, child.id), style=dim)
    title = (child.title or "").strip()
    if title:
        left.append("  ")
        left.append(title, style=dim)
    size = Text("")
    if child.size is not None:
        size = phase_size_chip(child.size)
        if closed and size.plain.strip():
            size.stylize(COLOR_MUTED)
    grid = Table.grid(expand=True, padding=(0, 0, 0, 2))
    grid.add_column(ratio=1, overflow="ellipsis")
    grid.add_column(justify="right", no_wrap=True)
    grid.add_row(left, size)
    return grid


def _relative_child_id(parent_id: str, child_id: str) -> str:
    prefix = f"{parent_id}."
    if child_id.startswith(prefix):
        return child_id[len(parent_id) :]
    return child_id


def _dependency_block(
    heading: str,
    issues: tuple[Issue | None, ...],
    *,
    palette: BeadCardPalette,
) -> RenderableType | None:
    if not issues:
        return None
    rows: list[RenderableType] = [Text(heading, style=COLOR_LABEL)]
    for issue in issues:
        rows.append(_dependency_row(issue, palette=palette))
    return Group(*rows)


def _dependency_row(issue: Issue | None, *, palette: BeadCardPalette) -> Text:
    text = Text()
    if issue is None:
        text.append("?")
        return text
    glyph, color = status_glyph(issue, palette)
    text.append(glyph, style=color)
    text.append(" ")
    text.append(issue.id)
    title = (issue.title or "").strip()
    if title:
        text.append(" · ")
        text.append(title)
    return text
