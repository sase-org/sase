"""Promoted task-type sections projected onto BEAD lane summaries."""

from __future__ import annotations

from sase.bead.model import Issue
from sase.task_type_presentation import task_type_presentation
from sase.task_types import render_task_type_sections

from ._agent_associated_plan_types import BeadSectionSummary, normalize_bead_notes


def resolve_bead_sections(issue: Issue) -> tuple[BeadSectionSummary, ...]:
    """Return ``issue``'s render-ready sections in spec-declared order.

    Reads the task-type registry, so callers must stay inside the deferred
    detail-header enrichment worker. A broken plugin degrades to no sections
    rather than hiding the rest of the bead.
    """
    try:
        rendered = render_task_type_sections(issue)
    except Exception:
        return ()
    if not rendered:
        return ()
    accent_color = task_type_presentation(issue.task_type).accent_color
    sections = []
    for section in rendered:
        lines = _section_lines(str(section.get("value") or ""), title=issue.title)
        if lines:
            label = str(section.get("label") or section.get("field") or "")
            sections.append(BeadSectionSummary(label, lines, accent_color))
    return tuple(sections)


def _section_lines(value: str, *, title: str) -> tuple[str, ...]:
    """Split a section value into authored lines, without a repeated title.

    The lane already shows the title one row up, so an exact repeat is noise.
    A stored title that was shortened no longer matches, which keeps the full
    wording visible here.
    """
    text = _strip_blank_edges(value)
    first, _, rest = text.partition("\n")
    if first.strip() == title.strip() and (body := _strip_blank_edges(rest)):
        text = body
    return tuple(text.split("\n")) if text else ()


def _strip_blank_edges(text: str) -> str:
    """Drop blank edge lines while keeping the first line's indentation."""
    if normalize_bead_notes(text) is None:
        return ""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while not lines[0].strip():
        lines.pop(0)
    while not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)
