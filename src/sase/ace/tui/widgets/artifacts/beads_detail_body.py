"""Markdown body sections for the shared bead presentation."""

from __future__ import annotations

from sase.bead.flag_fields import flag_fields
from sase.bead.model import Issue
from sase.bead.note_presentation import NOTE_SECTION_LABEL, bead_note_label
from sase.bead.plus_one_presentation import (
    PLUS_ONE_SECTION_LABEL,
    POST_CLOSE_EVIDENCE_MARKER,
    evidence_recorded_after_current_close,
    plus_one_evidence_label,
)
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


def plus_one_evidence_markdown(issue: Issue) -> list[str]:
    if not issue.plus_one_evidence:
        return []
    from sase.bead.attachment_presentation import (
        attachment_descriptor,
        prose_with_chips,
    )

    lines = ["", f"## {PLUS_ONE_SECTION_LABEL.title()}", ""]
    for index, evidence in enumerate(issue.plus_one_evidence):
        if index:
            lines.append("")
        label = plus_one_evidence_label(evidence).replace("`", "\\`")
        if evidence_recorded_after_current_close(issue, evidence):
            label = f"{label} {POST_CLOSE_EVIDENCE_MARKER}"
        lines.append(f"> [!TIP] **{label}**")
        if evidence.observed_since:
            lines.append(f"> **Observed since:** {evidence.observed_since}")
        attachments = getattr(evidence, "attachments", ())
        note_text = evidence.note
        if attachments:
            note_text = prose_with_chips(
                note_text, [attachment.name for attachment in attachments]
            )
        lines.extend(f"> {line}" if line else ">" for line in note_text.splitlines())
        if attachments:
            lines.append(">")
            lines.append("> **Attachments:**")
            for attachment in attachments:
                lines.append(
                    f"> - {attachment_descriptor(name=attachment.name, mime_type=attachment.mime_type, image=attachment.image, size_bytes=attachment.size_bytes, sha256=attachment.sha256, visibility=getattr(attachment, 'visibility', None))}"
                )
        if evidence.refs:
            lines.append(">")
            lines.append(f"> **Refs:** {', '.join(evidence.refs)}")
    return lines


def note_markdown(issue: Issue) -> list[str]:
    if not issue.notes:
        return []
    lines = ["", f"## {NOTE_SECTION_LABEL.title()} ({len(issue.notes)})", ""]
    for ordinal, note in enumerate(issue.notes, start=1):
        if ordinal > 1:
            lines.append("")
        lines.extend(
            [
                f"### {bead_note_label(note, ordinal, relative=True)}",
                "",
            ]
        )
        attachments = getattr(note, "attachments", ())
        if attachments:
            # Pure render: chips plus a compact descriptor strip. The Markdown
            # body cannot host Rich renderables (cell thumbnails), and render
            # paths must not stat the CAS (tui_perf rule 8), so availability
            # badges and pixels live behind the open-attachments viewer key.
            from sase.bead.attachment_presentation import (
                attachment_descriptor,
                prose_with_chips,
            )

            prose = prose_with_chips(
                note.text, [attachment.name for attachment in attachments]
            )
            lines.extend(prose.splitlines() or [""])
            lines.append("")
            lines.append("**Attachments:**")
            for attachment in attachments:
                lines.append(
                    f"- {attachment_descriptor(name=attachment.name, mime_type=attachment.mime_type, image=attachment.image, size_bytes=attachment.size_bytes, sha256=attachment.sha256, visibility=getattr(attachment, 'visibility', None))}"
                )
        else:
            lines.append(note.text)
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
    "note_markdown",
    "plus_one_evidence_markdown",
]
