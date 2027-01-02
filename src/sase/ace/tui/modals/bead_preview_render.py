"""Public render helpers, metadata, and description for the ACE bead preview card."""

from __future__ import annotations

from pathlib import Path

from rich.console import RenderableType
from rich.table import Table
from rich.text import Text

from sase.ace.tui.models.bead_preview import BeadPreview
from sase.bead.model import Issue, Status
from sase.bead.standing import STANDING_STATE_STYLES
from sase.bead_time_presentation import (
    BEAD_TIME_UNKNOWN_LABEL,
    bead_age_label,
    bead_created_label,
)
from sase.sdd.plan_display import plan_research_text
from sase.task_types import (
    TASK_TYPE_BODY_SEPARATOR,
    render_task_type_display_block,
    render_task_type_sections_markdown,
)

from ._bead_preview_related import (
    build_bead_related,
    children_are_phases,
    numbered_child_count,
)
from ._bead_preview_styles import (
    COLOR_LABEL,
    BeadCardPalette,
    bead_card_palette,
)
from ._bead_preview_title import (
    build_bead_loading_title,
    build_bead_title,
    build_bead_why,
)

#: A bead with a long log would make the card slow to draw and to read.
_SHOWN_NOTES = 20


def build_bead_meta(
    preview: BeadPreview,
    *,
    accent: str | None = None,
) -> RenderableType:
    """Build the dim-label property grid for a loaded preview."""
    issue = preview.issue
    rows: list[tuple[str, str | Text]] = []
    project_label = preview.store.project_label
    if project_label:
        rows.append(("Project", project_label))
    if preview.standing is not None:
        glyph, style = STANDING_STATE_STYLES[preview.standing.state]
        state = Text(f"{glyph} {preview.standing.state}", style=style)
        if preview.standing.state == "paused":
            state.append(f" · {issue.task_type_fields.get('paused_reason', '')}")
        rows.append(("State", state))
        rows.extend(preview.standing.facts)
    plan_row = _plan_row(preview)
    if plan_row is not None:
        rows.append(plan_row)
    if preview.plan_research:
        rows.append(("Research", plan_research_text(preview.plan_research)))
    if issue.assignee:
        rows.append(("Assignee", issue.assignee))
    if issue.owner:
        rows.append(("Owner", issue.owner))
    if issue.model:
        rows.append(("Model", issue.model))
    created = bead_created_label(issue.created_at)
    if created and created != BEAD_TIME_UNKNOWN_LABEL:
        rows.append(("Created", created))
    updated = _relative_age(issue.updated_at)
    if updated:
        rows.append(("Updated", updated))
    if issue.status == Status.CLOSED:
        closed = _closed_value(issue)
        if closed:
            rows.append(("Closed", closed))
    notes = _notes_value(issue)
    if notes is not None:
        rows.append(("Notes", notes))

    grid = Table.grid(expand=True, padding=(0, 2, 0, 0))
    grid.add_column(no_wrap=True)
    grid.add_column(ratio=1, overflow="fold")
    for label, value in rows:
        rendered = value if isinstance(value, Text) else Text(value, style=accent or "")
        grid.add_row(Text(label, style=COLOR_LABEL), rendered)
    return grid


def bead_description_markdown(issue: Issue) -> str:
    """Return the card's body Markdown, or empty when it should stay dim.

    Promoted sections lead, and only then does the description need its own
    heading to be told apart from them.
    """
    prose = f"\n\n{TASK_TYPE_BODY_SEPARATOR}\n\n".join(
        part
        for part in (
            (issue.description or "").strip(),
            render_task_type_display_block(issue).strip(),
        )
        if part
    )
    sections = render_task_type_sections_markdown(issue)
    if not sections:
        return prose
    return f"{sections}\n\n## Description\n\n{prose}" if prose else sections


def bead_notes_markdown(issue: Issue) -> str:
    """Return the newest notes in full, oldest first, or empty without notes."""
    from sase.ace.tui.widgets.artifacts.beads_note_body import note_markdown

    return "\n".join(note_markdown(issue, newest=_SHOWN_NOTES))


def _abbreviate_home(path: str) -> str:
    """Replace the home directory prefix with ``~``."""
    home = str(Path.home())
    prefix = home.rstrip("/\\")
    if path == prefix or path == home:
        return "~"
    sep = "/" if "/" in home else "\\"
    if path.startswith(prefix + sep):
        return "~" + path[len(prefix) :]
    return path


def _plan_row(preview: BeadPreview) -> tuple[str, str | Text] | None:
    label = "Plan (epic)" if preview.plan_source == "parent" else "Plan"
    if preview.plan_path:
        return label, _abbreviate_home(preview.plan_path)
    if preview.plan_reference:
        value = Text(preview.plan_reference)
        value.append(" cannot resolve", style="bold red")
        return label, value
    if preview.plan_source is not None:
        return label, Text("cannot resolve", style="bold red")
    return None


def _closed_value(issue: Issue) -> str:
    closed = _relative_age(issue.closed_at)
    reason = (issue.close_reason or "").strip()
    if closed and reason:
        return f"{closed} · {reason}"
    if closed:
        return closed
    return reason


def _notes_value(issue: Issue) -> str | None:
    notes = issue.notes
    if not notes:
        return None
    latest = notes[-1]
    count = len(notes)
    age = bead_age_label(latest.timestamp)
    if age == "now":
        return f"{count} · latest now"
    if age:
        return f"{count} · latest {age} ago"
    return str(count)


def _relative_age(value: str | None) -> str:
    age = bead_age_label(value)
    if not age:
        return ""
    if age == "now":
        return age
    return f"{age} ago"


__all__ = [
    "BeadCardPalette",
    "bead_card_palette",
    "bead_description_markdown",
    "bead_notes_markdown",
    "build_bead_loading_title",
    "build_bead_meta",
    "build_bead_related",
    "build_bead_title",
    "build_bead_why",
    "children_are_phases",
    "numbered_child_count",
]
