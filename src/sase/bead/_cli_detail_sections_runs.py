"""The RUNS section and the For line of human-readable bead details."""

from __future__ import annotations

from rich.cells import cell_len

from sase.bead.cli_dep_render import ANSI_BOLD_BLUE
from sase.bead.cli_detail_resolution import IssueDetail
from sase.bead.cli_detail_style import DetailPalette
from sase.bead.run_presentation import (
    RUNS_SECTION_LABEL,
    WORKS_ON_LABEL,
    run_view,
    runs_total_label,
    works_on_close_label,
)


def render_run_lines(detail: IssueDetail, *, palette: DetailPalette) -> list[str]:
    """Render every run on this bead as an aligned row, newest first."""
    rows = [run_view(run) for run in detail.runs]
    heading = RUNS_SECTION_LABEL
    if detail.run_history is not None:
        heading += f" · {runs_total_label(detail.run_history.total, len(rows))}"
    if not rows:
        return ["", palette.section(heading)] if detail.run_history is not None else []
    id_width = max(cell_len(row.run_id) for row in rows)
    state_width = max(cell_len(row.state) for row in rows)
    return [
        "",
        palette.section(heading),
        *(
            f"  {palette.accent(row.glyph, row.cli_style)} "
            f"{palette.accent(row.run_id, ANSI_BOLD_BLUE)}"
            f"{' ' * (id_width - cell_len(row.run_id))}   "
            f"{palette.accent(row.state, row.cli_style)}"
            f"{' ' * (state_width - cell_len(row.state))}   {row.headline}"
            for row in rows
        ),
        *(
            [f"  {palette.separator('→')} sase standing log {detail.issue.id}"]
            if detail.run_history is not None
            else []
        ),
    ]


def render_works_on_line(detail: IssueDetail, *, palette: DetailPalette) -> str | None:
    """Render the bead this run works on, and what the run's end means for it."""
    works_on = detail.issue.works_on
    if works_on is None or detail.works_on is None:
        return None
    named = detail.works_on.issue
    title = named.title if named is not None else palette.dangling("(not found)")
    dot = palette.separator("·")
    return (
        f"{palette.label(WORKS_ON_LABEL)} "
        f"{palette.accent(works_on.bead_id, ANSI_BOLD_BLUE)} {dot} {title} {dot} "
        f"{works_on_close_label(works_on)}"
    )
