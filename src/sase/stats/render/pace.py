"""Commit-pace formatting shared by Rich, TUI, and Markdown reports."""

from __future__ import annotations

from collections import OrderedDict
from datetime import date, datetime, timedelta
import math

from rich.text import Text

from sase.stats.project.models import (
    ProjectStatsOutput,
    ProjectStatsPace,
    ProjectStatsPortfolio,
    ProjectStatsProject,
)
from sase.stats.project.view import ProjectStatsView
from sase.stats.render._text import DASH, STATS_ACCENT, project_border_style
from sase.stats.render.context import RenderContext
from sase.stats.render.primitives import commit_sparkline, format_count

PACE_MIN_RANGE_SECONDS = 25 * 3600

_Subject = ProjectStatsProject | ProjectStatsPortfolio
_Unit = str


def pace_visible(view: ProjectStatsView) -> bool:
    """Whether the selected range is long enough to show daily pace surfaces."""
    selected = view.query.range
    return selected.end_ts - selected.start_ts > PACE_MIN_RANGE_SECONDS


def _format_per_day(value: float | None) -> str:
    """Format a commit/day value for table cells and cards."""
    if value is None or not math.isfinite(value):
        return DASH
    if value == 0:
        return "0"
    if value < 0.05:
        return "<0.1"
    if value < 100:
        return f"{value:.1f}"
    return format_count(value)


def per_day_cell(output: ProjectStatsOutput | None) -> str:
    """Return the table value, preserving a dash for unavailable or old wires."""
    if output is None or output.pace is None:
        return DASH
    return _format_per_day(output.pace.commits_per_day)


def _pace_bins(
    pace: ProjectStatsPace, max_cells: int
) -> tuple[_Unit, tuple[float, ...]]:
    """Return calendar-bin averages using the first unit that fits the cap."""
    days = _daily_dates(pace)
    if not days:
        return "day", ()
    cap = max(1, max_cells)
    for unit in ("day", "week", "month", "quarter", "year"):
        grouped: OrderedDict[object, list[int]] = OrderedDict()
        for day, count in zip(days, pace.daily, strict=True):
            grouped.setdefault(_bin_key(day, unit), []).append(count)
        if len(grouped) <= cap:
            return unit, tuple(sum(values) / len(values) for values in grouped.values())
    # Years alone exceed the cap: group adjacent calendar years into the
    # smallest uniform integer-year span that fits, anchored to the first
    # represented calendar year. Each cell averages its represented days
    # (including quiet days and partial edge years) so coverage stays full
    # and day-weighted instead of averaging yearly averages.
    years = sorted({day.year for day in days})
    first_year = years[0]
    num_years = len(years)
    span = 2
    while span < num_years and (num_years + span - 1) // span > cap:
        span += 1
    spanned: OrderedDict[int, list[int]] = OrderedDict()
    for day, count in zip(days, pace.daily, strict=True):
        spanned.setdefault((day.year - first_year) // span, []).append(count)
    return (
        f"{span}-year",
        tuple(sum(values) / len(values) for values in spanned.values()),
    )


def _peak_day(pace: ProjectStatsPace) -> tuple[int, date] | None:
    """Return the busiest local day, using the most recent day to break ties."""
    days = _daily_dates(pace)
    if not days:
        return None
    index = max(range(len(days)), key=lambda item: (pace.daily[item], days[item]))
    return pace.daily[index], days[index]


def render_pace_line(
    view: ProjectStatsView, subject: _Subject, ctx: RenderContext
) -> Text | None:
    """Build the card's pace row, or omit it for short and old-core views."""
    if not pace_visible(view) or subject.output is None or subject.output.pace is None:
        return None
    pace = subject.output.pace
    text = Text()
    text.append(_format_per_day(pace.commits_per_day), style="bold")
    text.append(" commits/day")
    if not any(pace.daily):
        text.stylize("dim")
        return text

    unit, values = _pace_bins(pace, _cell_cap(ctx.width))
    accent = project_border_style(view) if len(view.projects) == 1 else STATS_ACCENT
    text.append("  ")
    text.append_text(
        commit_sparkline(values, style=accent, ascii_fallback=not ctx.unicode)
    )
    peak = _peak_day(pace)
    if peak is not None:
        if unit != "day":
            text.append(f"  {_unit_adjective(unit)}")
        text.append(f"  peak {_format_peak(peak, view, ctx)}")
    _append_clamp_note(text, view, pace, ctx)
    return text


def pace_markdown_line(
    view: ProjectStatsView, subject: _Subject, ctx: RenderContext
) -> str | None:
    """Build the Markdown card pace line, with a plain-text sparkline."""
    if not pace_visible(view) or subject.output is None or subject.output.pace is None:
        return None
    pace = subject.output.pace
    parts = [f"**PACE** {_format_per_day(pace.commits_per_day)} commits/day"]
    if not any(pace.daily):
        return parts[0]
    unit, values = _pace_bins(pace, 32)
    peak = _peak_day(pace)
    if peak is not None:
        if unit != "day":
            parts.append(_unit_adjective(unit))
        parts.append(f"peak {_format_peak(peak, view, ctx)}")
    sparkline = commit_sparkline(values, style="", ascii_fallback=not ctx.unicode).plain
    parts.append(f"`{sparkline}`")
    line = " · ".join(parts)
    if _is_clamped(view, pace):
        line += (
            f" · since first commit {_format_date(_daily_dates(pace)[0], view, ctx)}"
        )
    return line


def _cell_cap(width: int) -> int:
    if width >= 100:
        return 32
    if width >= 80:
        return 24
    if width >= 60:
        return 16
    return 12


def _daily_dates(pace: ProjectStatsPace) -> tuple[date, ...]:
    if not pace.daily:
        return ()
    first = date.fromisoformat(pace.first_day)
    return tuple(first + timedelta(days=index) for index in range(len(pace.daily)))


def _bin_key(day: date, unit: _Unit) -> object:
    if unit == "day":
        return day
    if unit == "week":
        return day - timedelta(days=day.weekday())
    if unit == "month":
        return day.year, day.month
    if unit == "quarter":
        return day.year, (day.month - 1) // 3 + 1
    return day.year


def _unit_adjective(unit: _Unit) -> str:
    if unit.endswith("-year"):
        return f"{unit} averages"
    return {
        "week": "weekly",
        "month": "monthly",
        "quarter": "quarterly",
        "year": "yearly",
    }.get(unit, "daily")


def _format_peak(
    peak: tuple[int, date], view: ProjectStatsView, ctx: RenderContext
) -> str:
    count, day = peak
    end_year = datetime.fromtimestamp(view.query.range.end_ts, ctx.timezone).year
    suffix = f", {day.year}" if day.year != end_year else ""
    return f"{format_count(count)} on {day.strftime('%b %d')}{suffix}"


def _format_date(day: date, view: ProjectStatsView, ctx: RenderContext) -> str:
    end_year = datetime.fromtimestamp(view.query.range.end_ts, ctx.timezone).year
    suffix = f", {day.year}" if day.year != end_year else ""
    return f"{day.strftime('%b %d')}{suffix}"


def _is_clamped(view: ProjectStatsView, pace: ProjectStatsPace) -> bool:
    return bool(pace.daily) and pace.window_start_ts > view.query.range.start_ts


def _append_clamp_note(
    text: Text, view: ProjectStatsView, pace: ProjectStatsPace, ctx: RenderContext
) -> None:
    if _is_clamped(view, pace):
        text.append(
            f" · since first commit {_format_date(_daily_dates(pace)[0], view, ctx)}"
        )


__all__ = [
    "PACE_MIN_RANGE_SECONDS",
    "pace_markdown_line",
    "pace_visible",
    "per_day_cell",
    "render_pace_line",
]
