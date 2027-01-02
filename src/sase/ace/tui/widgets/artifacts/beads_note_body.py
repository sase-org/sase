"""+1 evidence, notes and other changes in the bead detail body.

Loaded on first use, not with the app: the first paint shows no bead detail.
"""

from __future__ import annotations

import re

from sase.bead.changes.delivery import BeadDelivery, DeliverySteps
from sase.bead.model import Issue
from sase.bead.note_presentation import NOTE_SECTION_LABEL, bead_note_label
from sase.bead.plus_one_presentation import (
    PLUS_ONE_SECTION_LABEL,
    POST_CLOSE_EVIDENCE_MARKER,
    evidence_recorded_after_current_close,
    plus_one_evidence_label,
)

_MARKDOWN_MARKS = re.compile(r"[\\`*_{}\[\]()#+\-!~|<>]")
_ESCAPED = r"\\\g<0>"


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


def note_markdown(
    issue: Issue, delivery: BeadDelivery | None = None, *, newest: int | None = None
) -> list[str]:
    """Render each note, with how far it got when *delivery* knows.

    With *newest*, a longer log keeps only that many notes, under their own
    numbers, and says that ``Enter`` shows the rest.
    """
    if not issue.notes:
        return []
    total = len(issue.notes)
    older = 0 if newest is None else max(0, total - newest)
    lines = ["", f"## {NOTE_SECTION_LABEL.title()} ({total})", ""]
    if older:
        plural = "" if older == 1 else "s"
        lines.extend(
            [f"*{older} older note{plural} not shown. Enter shows them all.*", ""]
        )
    for ordinal, note in enumerate(issue.notes[older:], start=older + 1):
        if ordinal > older + 1:
            lines.append("")
        lines.extend([f"### {bead_note_label(note, ordinal, relative=True)}", ""])
        steps = DeliverySteps() if delivery is None else delivery.note_steps(note)
        if steps.labels:
            # The heading does not wrap, so a step at its end could be cut off.
            style = "- {}" if steps.named else "*{}*"
            lines.extend([*(style.format(label) for label in steps.labels), ""])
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


def edit_markdown(delivery: BeadDelivery | None) -> list[str]:
    """Render how far each change got that no note shows."""
    lines: list[str] = []
    for summary, steps in [] if delivery is None else delivery.edits():
        # Its glyph and its names are text, not Markdown.
        lines.append(f"- {_MARKDOWN_MARKS.sub(_ESCAPED, summary)}{steps.suffix}")
        lines.extend(f"    - {line}" for line in steps.lines)
    return ["", "## Changes", "", *lines] if lines else []


__all__ = ["edit_markdown", "note_markdown", "plus_one_evidence_markdown"]
