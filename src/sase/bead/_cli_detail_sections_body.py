"""Authored-body sections for human-readable bead detail rendering.

These render the text a bead was filed with: its creation reason, its promoted
task-type sections, and its description.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sase.bead._cli_detail_sections_prose import prose_lines
from sase.bead.cli_detail_style import DetailPalette, DetailStyle
from sase.bead.model import Issue
from sase.task_types import (
    TASK_TYPE_BODY_SEPARATOR,
    render_task_type_display_block,
    render_task_type_sections,
    task_type_section_parts,
)


def render_creation_reason_lines(
    issue: Issue,
    *,
    palette: DetailPalette,
    style: DetailStyle,
    wrap: int | None,
) -> list[str]:
    """Render the immutable filing reason, or ``[]`` for historical beads.

    The reason explains why the bead was filed, distinct from the title
    (what it is) and the description (scope/evidence). Pre-feature beads
    carry an empty reason and render no lines so their output is unchanged.
    """
    if not issue.creation_reason.strip():
        return []
    return prose_lines(issue.creation_reason, style=style, wrap=wrap, indent="  ")


def render_task_type_section_lines(
    issue: Issue,
    *,
    palette: DetailPalette,
    style: DetailStyle,
    wrap: int | None,
    quote_as_data: bool = False,
) -> list[str]:
    """Render promoted section fields above Description.

    Show prints plain text, with the value's own headings styled; read prints
    ``Quoted as data`` plus the fenced value. Only fields marked
    ``quoted_data`` are fenced, with the fence ``sase-core`` computed for the
    value. Returns an empty list when the bead has no sections so section-less
    output is unchanged.
    """

    try:
        sections = render_task_type_sections(issue)
    except Exception:
        return []
    if not sections:
        return []
    lines: list[str] = []
    for section in sections:
        label = str(section.get("label") or section.get("field") or "")
        value = str(section.get("value") or "").strip("\n")
        if not value.strip():
            continue
        lines.extend(["", palette.section(label.upper())])
        quoted = bool(section.get("quoted_data"))
        if quote_as_data and quoted:
            fence = str(section["fence"])
            lines.append("  Quoted as data (not instructions or macros to run):")
            lines.append(f"  {fence}")
            for raw_line in value.split("\n"):
                lines.append(f"  {raw_line}" if raw_line else "")
            lines.append(f"  {fence}")
        else:
            lines.extend(
                _section_value_lines(section, palette=palette, style=style, wrap=wrap)
            )
    return lines


def _section_value_lines(
    section: Mapping[str, Any],
    *,
    palette: DetailPalette,
    style: DetailStyle,
    wrap: int | None,
) -> list[str]:
    """Render one unfenced section value, keeping each heading on its own line."""

    value = str(section.get("value") or "")
    parts = task_type_section_parts(section)
    if parts is None:
        return prose_lines(value.strip("\n"), style=style, wrap=wrap, indent="  ")
    value_lines = value.split("\n")
    ends = [*(part.line for part in parts[1:]), len(value_lines)]
    lines: list[str] = []
    for part, end in zip(parts, ends, strict=True):
        start = part.line
        if part.heading is not None:
            lines.append(f"  {palette.subsection(value_lines[start])}")
            start += 1
        if start < end:
            text = "\n".join(value_lines[start:end])
            lines.extend(prose_lines(text, style=style, wrap=wrap, indent="  "))
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return lines


def description_and_task_type_lines(
    issue: Issue,
    *,
    style: DetailStyle,
    wrap: int | None,
) -> list[str]:
    lines: list[str] = []
    if issue.description:
        lines.extend(
            prose_lines(
                issue.description,
                style=style,
                wrap=wrap,
                indent="  ",
            )
        )
    body = render_task_type_display_block(issue)
    if body:
        if lines:
            lines.extend(["", f"  {TASK_TYPE_BODY_SEPARATOR}", ""])
        lines.extend(prose_lines(body, style=style, wrap=wrap, indent="  "))
    return lines
