"""Note, change, and +1 evidence sections for human-readable bead detail."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, cast

from sase.artifact_ref_models import ArtifactRefContext
from sase.bead._cli_detail_sections_prose import prose_lines
from sase.bead.changes.delivery import BeadDelivery
from sase.bead.cli_detail_style import DetailPalette, DetailStyle
from sase.bead.model import Issue
from sase.bead.note_presentation import (
    NOTE_CLI_STYLE,
    NOTE_SECTION_LABEL,
    bead_note_label,
)
from sase.bead.plus_one_presentation import (
    PLUS_ONE_CLI_STYLE,
    PLUS_ONE_SECTION_LABEL,
    POST_CLOSE_CLI_STYLE,
    POST_CLOSE_EVIDENCE_MARKER,
    evidence_recorded_after_current_close,
    plus_one_evidence_label,
)
from sase.bead.reopen_presentation import (
    REOPEN_CLI_STYLE,
    REOPEN_EVIDENCE_MARKER,
    evidence_reopened_bead,
)


def render_bead_note_lines(
    issue: Issue,
    *,
    palette: DetailPalette,
    style: DetailStyle,
    wrap: int | None,
    images_mode: str = "never",
    delivery: BeadDelivery | None = None,
) -> list[str]:
    """Render one timestamped, attributed block for each note record."""

    if not issue.notes:
        return []
    lines = [
        "",
        palette.accent(f"{NOTE_SECTION_LABEL} ({len(issue.notes)})", NOTE_CLI_STYLE),
    ]
    for ordinal, note in enumerate(issue.notes, start=1):
        if ordinal > 1:
            lines.append("")
        label = bead_note_label(note, ordinal, relative=True)
        steps = None if delivery is None else delivery.note_steps(note)
        if steps is not None:
            label += steps.suffix
        lines.append(f"  {palette.accent(label, NOTE_CLI_STYLE)}")
        if steps is not None:
            lines.extend(f"     {palette.label(line)}" for line in steps.lines)
        if note.attachments:
            from sase.bead.attachment_presentation import (
                attachment_descriptor,
                attachment_status_lines,
                prose_with_chips,
            )

            prose = prose_with_chips(
                note.text, [attachment.name for attachment in note.attachments]
            )
            lines.extend(prose_lines(prose, style=style, wrap=wrap, indent="     "))
            lines.append("     ATTACHMENTS")
            for attachment in note.attachments:
                lines.append(
                    "       "
                    + attachment_descriptor(
                        name=attachment.name,
                        mime_type=attachment.mime_type,
                        image=attachment.image,
                        size_bytes=attachment.size_bytes,
                        sha256=attachment.sha256,
                        visibility=getattr(attachment, "visibility", None),
                    )
                )
                for status_line in attachment_status_lines(
                    bead_id=issue.id,
                    name=attachment.name,
                    sha256=attachment.sha256,
                    size_bytes=attachment.size_bytes,
                    origin=getattr(attachment, "origin", None),
                    visibility=getattr(attachment, "visibility", None),
                ):
                    lines.append(f"         {status_line}")
            lines.extend(
                _note_preview_lines(
                    note.attachments,
                    palette=palette,
                    images_mode=images_mode,
                )
            )
        else:
            lines.extend(prose_lines(note.text, style=style, wrap=wrap, indent="     "))
    return lines


def render_bead_edit_lines(
    delivery: BeadDelivery | None, *, palette: DetailPalette
) -> list[str]:
    """Render how far each change got that no note shows."""
    lines: list[str] = []
    for summary, steps in [] if delivery is None else delivery.edits():
        lines.append(f"  {summary}{steps.suffix}")
        lines.extend(f"      {palette.label(line)}" for line in steps.lines)
    return ["", palette.section("CHANGES"), *lines] if lines else []


def render_plus_one_evidence_lines(
    issue: Issue,
    *,
    palette: DetailPalette,
    style: DetailStyle,
    wrap: int | None,
    reference_context: ArtifactRefContext | None,
    images_mode: str = "never",
) -> list[str]:
    """Render structured corroboration without performing extra store reads."""

    from sase.artifact_ref_lists import (
        ArtifactRefListEntry,
        artifact_ref_list_display_lines,
        resolve_artifact_ref_list,
    )

    lines = [
        "",
        palette.accent(PLUS_ONE_SECTION_LABEL, PLUS_ONE_CLI_STYLE),
    ]
    for evidence in issue.plus_one_evidence:
        label = palette.accent(plus_one_evidence_label(evidence), PLUS_ONE_CLI_STYLE)
        if evidence_reopened_bead(evidence, issue.close_history):
            label += f"  {palette.accent(REOPEN_EVIDENCE_MARKER, REOPEN_CLI_STYLE)}"
        if evidence_recorded_after_current_close(issue, evidence):
            label += (
                f"  {palette.accent(POST_CLOSE_EVIDENCE_MARKER, POST_CLOSE_CLI_STYLE)}"
            )
        lines.append(f"  {label}")
        if evidence.observed_since:
            lines.append(
                f"    {palette.label('Observed since:')} {evidence.observed_since}"
            )
        attachments = getattr(evidence, "attachments", ())
        if attachments:
            from sase.bead.attachment_presentation import (
                attachment_descriptor,
                attachment_status_lines,
                prose_with_chips,
            )

            prose = prose_with_chips(
                evidence.note, [attachment.name for attachment in attachments]
            )
            lines.extend(prose_lines(prose, style=style, wrap=wrap, indent="    "))
            lines.append("     ATTACHMENTS")
            for attachment in attachments:
                lines.append(
                    "       "
                    + attachment_descriptor(
                        name=attachment.name,
                        mime_type=attachment.mime_type,
                        image=attachment.image,
                        size_bytes=attachment.size_bytes,
                        sha256=attachment.sha256,
                        visibility=getattr(attachment, "visibility", None),
                    )
                )
                for status_line in attachment_status_lines(
                    bead_id=issue.id,
                    name=attachment.name,
                    sha256=attachment.sha256,
                    size_bytes=attachment.size_bytes,
                    origin=getattr(attachment, "origin", None),
                    visibility=getattr(attachment, "visibility", None),
                ):
                    lines.append(f"         {status_line}")
            lines.extend(
                _note_preview_lines(
                    attachments,
                    palette=palette,
                    images_mode=images_mode,
                )
            )
        else:
            lines.extend(
                prose_lines(evidence.note, style=style, wrap=wrap, indent="    ")
            )
        if not evidence.refs:
            continue
        resolved_refs: Iterable[ArtifactRefListEntry | str] = evidence.refs
        if reference_context is not None:
            try:
                resolved_refs = resolve_artifact_ref_list(
                    evidence.refs,
                    context=reference_context,
                )
            except (OSError, RuntimeError, ValueError):
                pass
        lines.append(f"    {palette.label('Refs:')}")
        lines.extend(
            f"      {palette.path(line)}"
            for line in artifact_ref_list_display_lines(resolved_refs)
        )
    return lines


def _note_preview_lines(
    attachments: object,
    *,
    palette: DetailPalette,
    images_mode: str = "never",
) -> list[str]:
    """Render cell thumbnails and text previews for one note's attachments.

    Cheap path: ``never`` mode or no attachments returns ``[]`` without
    importing Pillow, git, or the CAS. ``kitty`` mode renders text previews
    only here; pixels are emitted directly outside the pager.
    """
    if images_mode not in ("cells", "kitty"):
        return []
    items: tuple[Any, ...] = tuple(cast(Any, attachments) or ())
    if not items:
        return []
    try:
        from sase.bead.show_images import (
            MAX_THUMBS_PER_NOTE,
            is_previewable_raster,
            preview_text_attachment,
            previews_enabled,
            render_cell_thumbnail,
            sanitize_text_line,  # noqa: F401 - re-exported for tests
            thumbnail_size,
        )
    except Exception:
        return []
    if not previews_enabled(images_mode):
        return []
    try:
        from sase.bead.attachment_presentation import (
            attachment_availability,
            attachment_view_path,
        )
    except Exception:
        return []
    import shutil as _shutil

    try:
        term_width = max(20, _shutil.get_terminal_size(fallback=(80, 24)).columns)
    except Exception:
        term_width = 80
    lines: list[str] = []
    thumbs = 0
    for attachment in items:
        name = str(getattr(attachment, "name", ""))
        mime_type = str(getattr(attachment, "mime_type", ""))
        sha256 = str(getattr(attachment, "sha256", ""))
        image = getattr(attachment, "image", None)
        if not name or not sha256:
            continue
        if attachment_availability(sha256) != "cached":
            continue
        view: str | None = None
        try:
            view = attachment_view_path(sha256, name)
        except Exception:
            view = None
        if view is None:
            lines.append(
                f"         {palette.placeholder('preview unavailable: missing view')}"
            )
            continue
        if is_previewable_raster(name, mime_type):
            if images_mode != "cells":
                continue
            if thumbs >= MAX_THUMBS_PER_NOTE:
                continue
            width, height = (0, 0)
            if isinstance(image, (list, tuple)) and len(image) == 2:
                try:
                    width, height = int(image[0]), int(image[1])
                except Exception:
                    width, height = (0, 0)
            columns, rows = thumbnail_size(width, height, term_width)
            rendered = render_cell_thumbnail(view, columns=columns, rows=rows)
            if rendered is None:
                lines.append(
                    f"         {palette.placeholder('preview unavailable: image could not be decoded')}"
                )
                continue
            thumbs += 1
            for rendered_line in rendered.splitlines():
                lines.append(f"         {rendered_line}" if rendered_line else "")
            continue
        if mime_type.lower().startswith("text/") or mime_type.lower() in {
            "application/json",
            "application/toml",
            "application/x-yaml",
            "application/yaml",
            "application/xml",
        }:
            previewed = preview_text_attachment(view)
            if not previewed:
                continue
            for preview_line in previewed:
                lines.append(f"         {palette.placeholder('│ ' + preview_line)}")
            continue
    return lines
