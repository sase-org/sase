"""The Drilldown's reset periods, which answer "do I waste it or run out?"."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from sase.integrations.provider_palette import provider_bar_style
from sase.stats.render.context import RenderContext
from sase.stats.render.primitives import fine_bar
from sase.stats.render.usage_charts import usage_left_style, usage_left_text

_MAX_LISTED = 8
# Two border cells and one cell of padding on each side.
_FRAME = 4
_COLUMN_GAP = 2
_MIN_BAR = 10
_MAX_BAR = 60
_WEEK = 7 * 86_400.0


@dataclass(frozen=True, slots=True)
class _Period:
    """One reset period that used some of the allowance."""

    start_ts: float
    # None while the period is still running.
    end_ts: float | None
    used: float
    ended: str
    ended_style: str


def usage_periods_panel(
    window: Mapping[str, Any],
    ctx: RenderContext,
    *,
    provider_id: str,
    now_ts: float,
    format_ts: Callable[[object], str],
) -> Panel:
    """Return one bar per period, newest first, and the lowest reading in range."""
    cycles = _cycles(window)
    used = [period for period in _periods(window, cycles) if period is not None]
    listed = used[:_MAX_LISTED]
    parts: list[RenderableType] = []
    if listed:
        parts.append(
            _table(
                listed,
                ctx,
                fill_style=provider_bar_style(provider_id),
                now_ts=now_ts,
                running="now" if _is_live(window) else "range end",
            )
        )
    note = _omitted_note(
        older=len(used) - len(listed), unused=len(cycles) - len(used), listed=bool(used)
    )
    if note:
        parts.append(Text(note, style="dim"))
    lowest = _lowest_reading(window, format_ts=format_ts)
    if lowest:
        parts.append(Text(lowest, style="dim"))
    return Panel(Group(*parts), title="Periods", border_style="dim", padding=(0, 1))


def _cycles(window: Mapping[str, Any]) -> list[tuple[float, Mapping[str, Any]]]:
    """Return every cycle with a known start, newest first."""
    items = window.get("cycles")
    return sorted(
        (
            (start_ts, cycle)
            for cycle in (items if isinstance(items, list) else ())
            if isinstance(cycle, Mapping)
            and (start_ts := _number(cycle.get("cycle_start_ts"))) is not None
        ),
        key=lambda item: item[0],
        reverse=True,
    )


def _periods(
    window: Mapping[str, Any], cycles: Sequence[tuple[float, Mapping[str, Any]]]
) -> list[_Period | None]:
    """Return each cycle's period, or None for one that used nothing."""
    periods: list[_Period | None] = []
    for index, (start_ts, cycle) in enumerate(cycles):
        if (_number(cycle.get("peak_used_percent")) or 0.0) <= 0:
            periods.append(None)
            continue
        # What a period leaves unused is what it still had at its end.
        used = _number(cycle.get("end_used_percent")) or 0.0
        end_ts = _number(cycle.get("actual_reset_ts"))
        if end_ts is None:
            end_ts = _number(cycle.get("last_observed_ts"))
        kind = cycle.get("reset_kind")
        if kind == "active" and index == 0:
            live = _live_used(window)
            used = used if live is None else live
            periods.append(_Period(start_ts, None, used, "active", "dim"))
        elif cycle.get("first_exhausted_ts") is not None:
            style = usage_left_style(0.0)
            periods.append(_Period(start_ts, end_ts, 100.0, "ran out", style))
        elif kind == "active":
            # Another account's last period; it was never seen to end.
            periods.append(_Period(start_ts, end_ts, used, "", ""))
        else:
            ended = "reset early" if kind == "early_reset" else "reset"
            periods.append(_Period(start_ts, end_ts, used, ended, ""))
    return periods


def _table(
    periods: Sequence[_Period],
    ctx: RenderContext,
    *,
    fill_style: str,
    now_ts: float,
    running: str,
) -> Table:
    """Give the bars whatever the text beside them does not need."""
    # One date style per table; a weekday is ambiguous from a week ago on.
    dated = any(now_ts - period.start_ts >= _WEEK for period in periods)
    starts = [_day_time(period.start_ts, ctx, dated=dated) for period in periods]
    arrow = "→" if ctx.unicode else "->"
    spans = [
        f"{start} {arrow} "
        + (
            running
            if period.end_ts is None
            else _day_time(period.end_ts, ctx, dated=dated)
        )
        for start, period in zip(starts, periods, strict=True)
    ]
    unused = [usage_left_text(period.used) for period in periods]
    ended = [period.ended for period in periods]
    other = (
        max(map(len, (*unused, "Unused")))
        + max(map(len, (*ended, "Ended")))
        + 3 * _COLUMN_GAP
    )
    heading, dates = "Period", spans
    room = ctx.width - _FRAME - other - max(map(len, dates))
    if room < _MIN_BAR:
        # The end is usually the next row's start, so it is the part to drop.
        heading, dates = "Started", starts
        room = ctx.width - _FRAME - other - max(map(len, (*dates, heading)))
    bar_width = max(1, min(room, _MAX_BAR))

    table = Table.grid(padding=(0, _COLUMN_GAP))
    table.add_column(no_wrap=True)
    table.add_column(no_wrap=True, width=bar_width)
    table.add_column(no_wrap=True, justify="right")
    table.add_column(no_wrap=True)
    table.add_row(heading, "Used", "Unused", "Ended", style="bold")
    for period, date, left in zip(periods, dates, unused, strict=True):
        table.add_row(
            date,
            _bar(period.used, bar_width, fill_style, ctx),
            left,
            Text(period.ended, style=period.ended_style),
        )
    return table


def _bar(used: float, width: int, style: str, ctx: RenderContext) -> Text:
    """Return the share used, followed by a thin track up to a full allowance."""
    bar = fine_bar(
        used, 100.0, width=width, style=style, ascii_fallback=not ctx.unicode
    )
    empty = width - len(bar.plain.rstrip(" "))
    if empty:
        track = "─" if ctx.unicode else "-"
        bar.right_crop(empty)
        bar.append(" " + track * (empty - 1), style="dim")
    return bar


def _day_time(ts: float, ctx: RenderContext, *, dated: bool) -> str:
    when = datetime.fromtimestamp(ts, ctx.timezone)
    day = f"{when:%b} {when.day:>2}" if dated else f"{when:%a}"
    return f"{day} {when:%H:%M}"


def _omitted_note(*, older: int, unused: int, listed: bool) -> str | None:
    """Count the periods the table leaves out, and say why."""
    if not older + unused:
        return None if listed else "No periods in this range."
    if not listed:
        return "Nothing was used in this range."
    reasons = [
        reason for reason, count in (("older", older), ("unused", unused)) if count
    ]
    noun = "period" if older + unused == 1 else "periods"
    return f"+{older + unused} {' or '.join(reasons)} {noun}"


def _lowest_reading(
    window: Mapping[str, Any], *, format_ts: Callable[[object], str]
) -> str | None:
    points = window.get("low_neighbours")
    for point in points if isinstance(points, list) else ():
        if not isinstance(point, Mapping):
            continue
        roles = point.get("roles")
        used = _number(point.get("used_percent"))
        is_low = point.get("role") == "low" or (
            isinstance(roles, list) and "low" in roles
        )
        if is_low and used is not None:
            when = format_ts(point.get("observed_at"))
            return f"Lowest reading: {usage_left_text(used)} · {when}"
    return None


def _is_live(window: Mapping[str, Any]) -> bool:
    """Return whether the range reaches now; a past range has no outlook."""
    return _mapping(window.get("burn")).get("outlook") is not None


def _live_used(window: Mapping[str, Any]) -> float | None:
    """Return the live reading, so the open period agrees with the header."""
    current = _mapping(window.get("current"))
    if not _is_live(window) or current.get("reset_passed"):
        return None
    return _number(current.get("used_percent"))


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


__all__ = ["usage_periods_panel"]
