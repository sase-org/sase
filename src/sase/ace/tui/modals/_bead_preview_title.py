"""Loading and loaded titles, chips, and progress for the bead preview card."""

from __future__ import annotations

from datetime import date

from rich.console import Group, RenderableType
from rich.table import Table
from rich.text import Text

from sase.bead.flag_fields import flag_fields, is_flag_bead
from sase.bead.model import BeadTier, Issue, IssueType, Resolution, Status
from sase.bead.plus_one_presentation import plus_one_badge
from sase.bead.snooze_presentation import snooze_wake_chip
from sase.bead_flag_presentation import FLAG_GLYPH, flag_due_chip, flag_key_chip
from sase.bead_status_presentation import bead_status_presentation
from sase.bead_type_presentation import bead_type_presentation
from sase.phase_size_presentation import phase_size_chip
from sase.plan_tier_presentation import normalize_plan_tier_value
from sase.task_type_presentation import task_type_chip
from sase.terminal_text import strip_terminal_controls

from ._bead_preview_styles import (
    COLOR_MUTED,
    BeadCardPalette,
    is_closed,
    status_glyph,
)

_COLOR_TITLE = "bold"
_PILL_FOREGROUND = "#1a1a1a"
_LOADING_GLYPH = "◌"
_PROGRESS_METER_CAP = 12


def _bead_identity(
    issue: Issue, *, plan_tier: str | None = None
) -> tuple[str, str, str]:
    """Return ``(glyph, label, type_key)`` for the identity row.

    *type_key* is ``plan``, ``phase``, ``task``, or ``flag``.
    """
    if is_flag_bead(issue):
        return FLAG_GLYPH, "FLAG", "flag"
    if issue.issue_type == IssueType.PLAN:
        if normalize_plan_tier_value(plan_tier) == "legend":
            return "✵", "LEGEND", "plan"
        glyph = bead_type_presentation(IssueType.PLAN).glyph
        if issue.tier == BeadTier.EPIC:
            return glyph, "EPIC", "plan"
        if issue.tier == BeadTier.PLAN:
            return glyph, "TALE", "plan"
        return glyph, "PLAN", "plan"
    if issue.issue_type == IssueType.PHASE:
        glyph = bead_type_presentation(IssueType.PHASE).glyph
        return glyph, "PHASE", "phase"
    glyph = bead_type_presentation(IssueType.TASK).glyph
    task_type = (issue.task_type or "").strip()
    if task_type:
        return glyph, f"TASK · {task_type}", "task"
    return glyph, "TASK", "task"


def build_bead_loading_title(
    bead_id: str,
    *,
    project_label: str,
    accent: str,
    breadcrumb: str | None = None,
) -> RenderableType:
    """Build the loading-state identity row: ``◌ <id>`` plus project."""
    identity = Text()
    identity.append(_LOADING_GLYPH, style=f"bold {accent}")
    identity.append(" ")
    identity.append(bead_id, style=_COLOR_TITLE)
    if project_label:
        first_line = Table.grid(expand=True, padding=(0, 0, 0, 2))
        first_line.add_column(ratio=1, overflow="ellipsis")
        first_line.add_column(justify="right", no_wrap=True)
        first_line.add_row(identity, Text(project_label, style=f"bold {accent}"))
        lines: list[RenderableType] = [first_line]
    else:
        lines = [identity]
    return _with_breadcrumb(lines, breadcrumb)


def build_bead_title(
    issue: Issue,
    *,
    project_label: str,
    palette: BeadCardPalette,
    children: tuple[Issue, ...] = (),
    breadcrumb: str | None = None,
    plan_tier: str | None = None,
) -> RenderableType:
    """Build the identity row, title, and chip row."""
    glyph, label, type_key = _bead_identity(issue, plan_tier=plan_tier)
    accent = "#FF8700" if label == "LEGEND" else palette.type_color(type_key)
    identity = Text()
    identity.append(glyph, style=f"bold {accent}")
    identity.append(" ")
    identity.append(label, style=f"bold {accent}")
    identity.append("  ")
    identity.append(issue.id, style=_COLOR_TITLE)

    if project_label:
        first_line = Table.grid(expand=True, padding=(0, 0, 0, 2))
        first_line.add_column(ratio=1, overflow="ellipsis")
        first_line.add_column(justify="right", no_wrap=True)
        first_line.add_row(identity, Text(project_label, style=f"bold {accent}"))
        lines: list[RenderableType] = [first_line]
    else:
        lines = [identity]

    title = (issue.title or "").strip()
    if title:
        lines.append(Text(title, style=_COLOR_TITLE))
    chips = _build_bead_chips(issue, palette=palette, children=children)
    if chips.plain.strip():
        lines.append(chips)
    return _with_breadcrumb(lines, breadcrumb)


def build_bead_why(why: str) -> Text:
    """Build the one dim line that says why the card shows this bead."""
    line = " ".join(strip_terminal_controls(why).split())
    return Text(f"↳ {line}", style=COLOR_MUTED, no_wrap=True, overflow="ellipsis")


def _build_bead_chips(
    issue: Issue,
    *,
    palette: BeadCardPalette,
    children: tuple[Issue, ...] = (),
) -> Text:
    """Build the status / size / type / flag / snooze / +1 / resolution chips."""
    text = Text()
    try:
        presentation = bead_status_presentation(issue.status)
    except ValueError:
        presentation = None
    if presentation is not None:
        status_key = (
            issue.status.value
            if isinstance(issue.status, Status)
            else str(issue.status)
        )
        color = palette.statuses.get(status_key, presentation.rich_color)
        human = presentation.label.replace("_", " ").lower()
        _append_chip(
            text,
            f"{presentation.tui_glyph} {human}",
            accent=color,
        )
    if issue.size is not None:
        _append_rich(text, phase_size_chip(issue.size))
    if issue.issue_type == IssueType.TASK and issue.task_type:
        _append_rich(text, task_type_chip(issue.task_type))
    fields = flag_fields(issue)
    if fields is not None:
        _append_rich(text, flag_key_chip(fields.key))
        try:
            due = flag_due_chip(
                fields.remove_by_date,
                fields.remove_by_release,
                today=date.today(),
                release=_current_release(),
            )
        except (ValueError, TypeError):
            due = None
        if due is not None and due.plain.strip():
            _append_rich(text, due)
    if issue.snooze is not None:
        wake = snooze_wake_chip(issue.snooze.until)
        if wake:
            _append_chip(text, wake, accent=palette.statuses.get("snoozed", "#6C6C6C"))
    badge = plus_one_badge(issue.plus_one_count)
    if badge:
        _append_chip(text, badge, accent=palette.task)
    if issue.status == Status.CLOSED and issue.resolution is not None:
        resolution = (
            issue.resolution.value
            if isinstance(issue.resolution, Resolution)
            else str(issue.resolution)
        )
        if resolution:
            _append_chip(
                text,
                resolution,
                accent=palette.statuses.get("closed", "#5FD787"),
            )
    if issue.issue_type == IssueType.PLAN and children:
        meter = _build_bead_progress_meter(children, palette=palette)
        if meter.plain.strip():
            if text.plain:
                text.append("  ")
            text.append_text(meter)
    return text


def _build_bead_progress_meter(
    children: tuple[Issue, ...],
    *,
    palette: BeadCardPalette,
) -> Text:
    """Build the chip-row meter: per-child glyphs, cap, and closed count."""
    text = Text()
    if not children:
        return text
    closed = sum(1 for child in children if is_closed(child))
    shown = children[:_PROGRESS_METER_CAP]
    for child in shown:
        glyph, color = status_glyph(child, palette)
        text.append(glyph, style=color)
    if len(children) > _PROGRESS_METER_CAP:
        text.append("…", style=COLOR_MUTED)
    text.append(f" {closed}/{len(children)} phases closed", style=COLOR_MUTED)
    return text


def _with_breadcrumb(
    lines: list[RenderableType],
    breadcrumb: str | None,
) -> RenderableType:
    if breadcrumb:
        crumb = Text()
        crumb.append("⌫ ", style=COLOR_MUTED)
        crumb.append(breadcrumb, style=COLOR_MUTED)
        lines.insert(0, crumb)
    if len(lines) == 1:
        return lines[0]
    return Group(*lines)


def _current_release() -> str:
    import sase

    return str(getattr(sase, "__version__", "") or "")


def _append_chip(text: Text, label: str, *, accent: str) -> None:
    if text.plain:
        text.append(" ")
    text.append(f" {label} ", style=f"bold {_PILL_FOREGROUND} on {accent}")


def _append_rich(text: Text, chip: Text) -> None:
    if not chip.plain.strip():
        return
    if text.plain:
        text.append(" ")
    text.append_text(chip)
