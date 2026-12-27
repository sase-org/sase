"""Lifecycle-record sections for human-readable bead detail rendering.

These render the records a bead picks up as it moves: its snooze, its worker's
return, its flag-removal thresholds, and its archived closes.
"""

from __future__ import annotations

import sase
from sase.bead._cli_detail_sections_prose import prose_lines
from sase.bead.cli_detail_style import DetailPalette, DetailStyle
from sase.bead.flag_due import flag_removal_due
from sase.bead.flag_fields import FlagFields, flag_fields
from sase.bead.model import Issue
from sase.bead.reopen_presentation import (
    REOPEN_CLI_STYLE,
    REOPEN_SECTION_LABEL,
    close_history_display_order,
    close_record_label,
    close_record_reopened_label,
)
from sase.bead.snooze_presentation import (
    SNOOZE_CLI_STYLE,
    SNOOZE_SECTION_LABEL,
    snooze_plus_one_label,
    snooze_until_label,
)
from sase.bead_time_presentation import bead_instant_label
from sase.core import time as core_time


def render_snooze_lines(
    issue: Issue,
    *,
    palette: DetailPalette,
    style: DetailStyle,
    wrap: int | None,
) -> list[str]:
    """Render the wake conditions a snoozed task is currently waiting on."""

    record = issue.snooze
    assert record is not None
    lines = [
        "",
        palette.accent(SNOOZE_SECTION_LABEL, SNOOZE_CLI_STYLE),
        f"  {palette.label('Until:')} "
        f"{palette.accent(snooze_until_label(record.until), SNOOZE_CLI_STYLE)}",
    ]
    if plus_one := snooze_plus_one_label(issue):
        lines.append(f"  {palette.label('+1 target:')} {plus_one}")
    lines.append(
        f"  {palette.label('Snoozed by:')} {record.snoozed_by} "
        f"{palette.separator('·')} {bead_instant_label(record.snoozed_at)}"
    )
    if record.reason:
        lines.append(f"  {palette.label('Reason:')}")
        lines.extend(prose_lines(record.reason, style=style, wrap=wrap, indent="    "))
    return lines


def render_return_lines(
    issue: Issue,
    *,
    palette: DetailPalette,
    style: DetailStyle,
    wrap: int | None,
) -> list[str]:
    """Render the worker's recorded return on a full bead read."""

    record = issue.return_record
    assert record is not None
    lines = [
        "",
        palette.section("RETURN"),
        f"  {palette.label('Outcome:')} {record.outcome.value}",
        f"  {palette.label('Summary:')}",
    ]
    lines.extend(prose_lines(record.summary, style=style, wrap=wrap, indent="    "))
    lines.append(f"  {palette.label('Check it:')}")
    lines.extend(prose_lines(record.verify, style=style, wrap=wrap, indent="    "))
    if record.evidence:
        lines.append(f"  {palette.label('Evidence:')}")
        lines.extend(f"    {palette.path(ref)}" for ref in record.evidence)
    elif record.no_evidence is not None:
        lines.append(f"  {palette.label('No evidence:')}")
        lines.extend(
            prose_lines(record.no_evidence, style=style, wrap=wrap, indent="    ")
        )
    if record.answer_digest is not None:
        lines.append(f"  {palette.label('Answer:')} {record.answer_digest}")
    lines.append(
        f"  {palette.label('Recorded by:')} {record.recorded_by} "
        f"{palette.separator('·')} {bead_instant_label(record.recorded_at)}"
    )
    if record.run:
        lines.append(f"  {palette.label('Run:')} {record.run}")
    return lines


def render_flag_lines(issue: Issue, *, palette: DetailPalette) -> list[str]:
    """Render a flag bead's registry key, removal thresholds, and due state."""

    fields: FlagFields | None = flag_fields(issue)
    assert fields is not None
    due_state = flag_removal_due(
        fields.remove_by_date,
        fields.remove_by_release,
        today=core_time.local_now().date(),
        release=sase.__version__,
    )
    return [
        "",
        palette.section("FLAG"),
        f"  {palette.label('Key:')} {fields.key}",
        f"  {palette.label('Remove by:')} {fields.remove_by_date} "
        f"{palette.separator('·')} {fields.remove_by_release}",
        f"  {palette.label('Due state:')} {due_state}",
    ]


def render_close_history_lines(
    issue: Issue,
    *,
    palette: DetailPalette,
    style: DetailStyle,
    wrap: int | None,
) -> list[str]:
    """Render archived close episodes newest first.

    This block never renders relative time: it is persisted verbatim into gate
    previews that gate validation re-derives and byte-compares, and the
    absolute date is the more useful fact at a go/no-go decision anyway.
    """

    lines = [
        "",
        palette.accent(REOPEN_SECTION_LABEL, REOPEN_CLI_STYLE),
    ]
    for record in close_history_display_order(issue.close_history):
        lines.append(
            f"  {palette.accent(close_record_label(record), REOPEN_CLI_STYLE)}"
        )
        if record.close_reason:
            lines.append(f"    {palette.label('Reason:')}")
            lines.extend(
                prose_lines(
                    record.close_reason,
                    style=style,
                    wrap=wrap,
                    indent="      ",
                )
            )
        else:
            # "No reason was ever recorded" is itself information, so this
            # renders a placeholder line rather than omitting the field.
            lines.append(
                f"    {palette.label('Reason:')} {palette.placeholder('(none)')}"
            )
        lines.append(f"    {close_record_reopened_label(record)}")
    return lines
