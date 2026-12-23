"""Markdown body sections for the shared bead presentation."""

from __future__ import annotations

from sase.bead.flag_fields import flag_fields
from sase.bead.model import Issue
from sase.bead.reopen_presentation import (
    close_history_display_order,
    close_record_label,
    close_record_reopened_label,
)
from sase.task_types import (
    TASK_TYPE_BODY_SEPARATOR,
    render_task_type_display_block,
    render_task_type_sections_markdown,
)


def description_markdown(issue: Issue) -> list[str]:
    """Render promoted sections, the description, then the task-type body.

    A bead with sections and nothing else to say omits the Description
    heading instead of showing its placeholder.
    """

    description = issue.description or ""
    body = render_task_type_display_block(issue)
    sections = render_task_type_sections_markdown(issue)
    lines = [sections, ""] if sections else []
    if sections and not (description.strip() or body):
        return [sections]
    lines.extend(["## Description", ""])
    if description:
        lines.append(description)
        if body:
            lines.extend(["", TASK_TYPE_BODY_SEPARATOR, "", body])
    elif body:
        lines.append(body)
    else:
        lines.append("_No description._")
    return lines


def close_history_markdown(issue: Issue) -> list[str]:
    if not issue.close_history:
        return []
    lines = ["## Previously Closed", ""]
    for index, record in enumerate(close_history_display_order(issue.close_history)):
        if index:
            lines.append("")
        reason = (record.close_reason or "(none)").replace("`", "\\`")
        lines.append(f"> [!WARNING] **{close_record_label(record)}**")
        lines.extend(f"> {line}" if line else ">" for line in reason.splitlines())
        lines.append(">")
        lines.append(f"> {close_record_reopened_label(record)}")
    lines.append("")
    return lines


def flag_markdown(issue: Issue) -> list[str]:
    fields = flag_fields(issue)
    if fields is None:
        return []
    return [
        "## Flag",
        "",
        f"- Key: `{_inline_code(fields.key)}`",
        f"- Remove by date: `{_inline_code(fields.remove_by_date)}`",
        f"- Remove by release: `v{_inline_code(fields.remove_by_release)}`",
        "",
    ]


def _inline_code(value: str) -> str:
    return value.replace("`", "\\`")


__all__ = [
    "close_history_markdown",
    "description_markdown",
    "flag_markdown",
]
