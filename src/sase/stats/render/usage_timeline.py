"""Time axis and per-column values behind the allowance charts.

This module decides *what* each chart column means; ``usage_charts`` decides how
it looks. ``sase-core`` measures history and projects the outlook. Nothing here
computes a rate or a projection: a forecast only joins two points the core sent.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from enum import Enum
from itertools import pairwise
from typing import Any

# Pollers are allowed to skip a beat; a longer hole is reported as missing.
_MAX_HELD_HOLE_SECONDS = 15 * 60.0
# A smaller drop between two periods is a sliding reset of an idle allowance.
_MIN_RESET_DROP = 1.0
# Closer resets than this would hide the levels between them.
_MIN_COLUMNS_PER_RESET = 8
_LABEL_GAP = 2
_EPSILON = 1e-6


class UsageColumnKind(Enum):
    """What one chart column shows."""

    LEVEL = "level"
    FORECAST = "forecast"
    EMPTY = "empty"
    RESET = "reset"
    GAP = "gap"
    BLANK = "blank"


@dataclass(frozen=True, slots=True)
class UsageColumn:
    """One column: its kind, and the percent left when it has a level.

    ``in_period`` is false where the allowance itself is unknown: before the
    first sample, and after the last thing the core projected.
    """

    kind: UsageColumnKind
    left: float = 0.0
    in_period: bool = True


@dataclass(frozen=True, slots=True)
class UsageTimeline:
    """Every column of one window's chart on the shared axis."""

    columns: tuple[UsageColumn, ...]
    now_column: int | None
    # Real resets too crowded to draw, to be printed as a count instead.
    hidden_resets: int


@dataclass(frozen=True, slots=True)
class UsageTimeAxis:
    """Equal-length columns with an edge exactly at ``now_ts``.

    For a range that ended in the past, ``now_ts`` is the end of that range and
    ``live`` is false.
    """

    now_ts: float
    step_seconds: float
    past_columns: int
    future_columns: int
    live: bool
    timezone: tzinfo

    @property
    def width(self) -> int:
        return self.past_columns + self.future_columns

    @property
    def start_ts(self) -> float:
        return self.now_ts - self.past_columns * self.step_seconds

    @property
    def end_ts(self) -> float:
        return self.now_ts + self.future_columns * self.step_seconds

    @property
    def now_column(self) -> int | None:
        """Return the column just before now, or None for a past range."""
        return self.past_columns - 1 if self.live else None

    def column_start(self, column: int) -> float:
        return self.now_ts + (column - self.past_columns) * self.step_seconds

    def column_of(self, ts: float) -> int:
        """Return the column containing *ts*, which may lie outside the axis.

        A future instant exactly on an edge belongs to the column it ends, so an
        axis that stops at a reset still has a column for that reset.
        """
        offset = (ts - self.now_ts) / self.step_seconds
        if offset <= 0:
            return min(
                self.past_columns - 1,
                self.past_columns + math.floor(offset + _EPSILON),
            )
        return self.past_columns + max(0, math.ceil(offset - _EPSILON) - 1)


@dataclass(frozen=True, slots=True)
class _AxisTick:
    """One labelled axis position; ``offset`` is where its label starts."""

    column: int
    offset: int
    label: str
    is_now: bool = False

    @property
    def end(self) -> int:
        return self.offset + len(self.label)


def usage_axis(
    windows: Sequence[Mapping[str, Any]],
    *,
    range_start_ts: float,
    range_end_ts: float,
    now_ts: float,
    all_time: bool,
    width: int,
    timezone: tzinfo,
) -> UsageTimeAxis | None:
    """Return the axis every chart on a page shares, or None without samples."""
    first_samples = [
        first for window in windows if (first := _first_sample_ts(window)) is not None
    ]
    if not first_samples:
        return None
    outlooks = [
        outlook for window in windows if (outlook := _outlook(window)) is not None
    ]
    live = bool(outlooks)
    end_ts = now_ts if live else range_end_ts
    start_ts = min(first_samples)
    if not all_time:
        start_ts = max(start_ts, range_start_ts)
    # A first reading taken this instant still needs one column to sit in.
    past = max(end_ts - start_ts, 1.0)
    reach = past if all_time else max(range_end_ts - range_start_ts, 1.0)
    future = max(
        (
            ts - end_ts
            for outlook in outlooks
            for ts in _outlook_ends(outlook)
            if 0 < ts - end_ts <= reach
        ),
        default=0.0,
    )
    width = max(width, 2 if future else 1)
    step, past_columns = _fit_columns(past, future, width)
    return UsageTimeAxis(
        now_ts=end_ts,
        step_seconds=step,
        past_columns=past_columns,
        # Rounding can leave one column over; the axis still fills its width.
        future_columns=width - past_columns,
        live=live,
        timezone=timezone,
    )


def usage_timeline(window: Mapping[str, Any], axis: UsageTimeAxis) -> UsageTimeline:
    """Return what each column of *axis* shows for one window."""
    resets = [ts for ts in _real_resets(window) if axis.start_ts <= ts < axis.now_ts]
    crowded = len(resets) * _MIN_COLUMNS_PER_RESET > axis.past_columns
    columns = _past_columns(window, axis, resets)
    live_left = _live_left(window) if axis.live else None
    if live_left is not None:
        columns[-1] = _level(live_left)
    if not crowded:
        for ts in resets:
            columns[axis.column_of(ts)] = UsageColumn(UsageColumnKind.RESET)
    columns.extend(_future_columns(window, axis, live_left))
    return UsageTimeline(
        columns=tuple(columns),
        now_column=axis.now_column,
        hidden_resets=len(resets) if crowded else 0,
    )


def usage_safe_pace(window: Mapping[str, Any], axis: UsageTimeAxis) -> dict[int, float]:
    """Return the percent left per future column that would just last to the reset.

    Only an allowance that runs out has one. The pace of one that lasts lies
    inside its forecast, where it could not be seen.
    """
    outlook = _outlook(window) or {}
    reset_ts = _number(outlook.get("reset_ts"))
    live_left = _live_left(window)
    if (
        outlook.get("state") != "runs_out"
        or live_left is None
        or reset_ts is None
        or reset_ts <= axis.now_ts
    ):
        return {}
    remaining = reset_ts - axis.now_ts
    pace: dict[int, float] = {}
    for column in range(axis.past_columns, axis.width):
        middle = axis.column_start(column) + axis.step_seconds / 2
        if middle >= reset_ts:
            break
        pace[column] = live_left * (1.0 - (middle - axis.now_ts) / remaining)
    return pace


def usage_column_burn(
    window: Mapping[str, Any], axis: UsageTimeAxis
) -> tuple[float, ...]:
    """Return the percent burned in each past column, or nothing without any burn.

    The core says how much burned in a bucket, not when inside it, so a bucket is
    spread evenly over the columns it overlaps. An axis drawn for this window
    alone covers all of its burn, so the columns add up to the range's total.
    """
    bins = window.get("bins")
    columns = [0.0] * axis.past_columns
    for item in bins if isinstance(bins, list) else ():
        bucket = _mapping(item)
        start_ts = _number(bucket.get("start_ts"))
        end_ts = _number(bucket.get("end_ts"))
        burned = _number(bucket.get("burned_percent"))
        if start_ts is None or end_ts is None or burned is None or burned <= 0:
            continue
        # The first and last bucket may reach past the ends of the axis.
        start_ts = min(max(start_ts, axis.start_ts), axis.now_ts)
        end_ts = min(end_ts, axis.now_ts)
        first = axis.column_of(start_ts)
        if end_ts <= start_ts:
            columns[first] += burned
            continue
        for column in range(first, axis.past_columns):
            overlap = min(end_ts, axis.column_start(column + 1)) - max(
                start_ts, axis.column_start(column)
            )
            if overlap <= 0:
                break
            columns[column] += burned * overlap / (end_ts - start_ts)
    return tuple(columns) if any(columns) else ()


def usage_axis_ticks(axis: UsageTimeAxis) -> tuple[_AxisTick, ...]:
    """Return "now" plus the densest calendar labels that stay readable."""
    calendar: list[_AxisTick] = []
    for step in _TICK_STEPS:
        # Skip steps too dense to label before walking their boundaries.
        if step.seconds / axis.step_seconds < step.min_label + _LABEL_GAP:
            continue
        ticks = [
            tick
            for ts, label in step.boundaries(axis)
            if (tick := _tick(axis, axis.column_of(ts), label)) is not None
        ]
        if all(_apart(left, right) for left, right in pairwise(ticks)):
            calendar = ticks
            break
    if axis.now_column is None:
        return tuple(calendar)
    now = _tick(axis, axis.now_column, "now", is_now=True)
    if now is None:
        return ()
    kept = [tick for tick in calendar if _apart(tick, now) or _apart(now, tick)]
    return tuple(sorted((*kept, now), key=lambda tick: tick.column))


def _fit_columns(past: float, future: float, width: int) -> tuple[float, int]:
    """Return the smallest column length that fits, and its past column count.

    Column counts only change where a column length divides one of the two spans
    evenly, so those lengths are the only candidates.
    """

    def columns(span: float, step: float) -> int:
        return math.ceil(span / step - _EPSILON)

    candidates = [
        span / count for span in (past, future) if span for count in range(1, width + 1)
    ]
    step = min(
        step
        for step in candidates
        if columns(past, step) + columns(future, step) <= width
    )
    return step, columns(past, step)


# --- past columns ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Bucket:
    """One sampled history bucket, as percent left."""

    start_ts: float
    end_ts: float
    low: float
    last: float

    def left_from(self, ts: float, resets: Sequence[float]) -> float:
        """Return the percent left this bucket contributes from *ts* on.

        A bucket that a reset splits mixes two periods. Its lowest value belongs
        to the old one, so a column after the reset reads the last value.
        """
        split = any(self.start_ts <= reset <= ts + _EPSILON for reset in resets)
        return self.last if split else self.low


def _past_columns(
    window: Mapping[str, Any], axis: UsageTimeAxis, resets: Sequence[float]
) -> list[UsageColumn]:
    buckets = _sampled_buckets(window)
    columns: list[UsageColumn] = []
    first = 0
    for index in range(axis.past_columns):
        start_ts = axis.column_start(index)
        end_ts = axis.column_start(index + 1)
        while first < len(buckets) and buckets[first].end_ts <= start_ts + _EPSILON:
            first += 1
        overlapping: list[_Bucket] = []
        for bucket in buckets[first:]:
            if bucket.start_ts >= end_ts - _EPSILON:
                break
            overlapping.append(bucket)
        if overlapping:
            columns.append(
                _level(min(item.left_from(start_ts, resets) for item in overlapping))
            )
            continue
        if not first:
            columns.append(UsageColumn(UsageColumnKind.BLANK, in_period=False))
            continue
        previous = buckets[first - 1]
        hole_end = buckets[first].start_ts if first < len(buckets) else axis.now_ts
        held = hole_end - previous.end_ts <= _MAX_HELD_HOLE_SECONDS + _EPSILON
        # The level after a reset inside the hole is unknown until it is sampled.
        reset_in_hole = any(
            previous.end_ts <= reset < end_ts - _EPSILON for reset in resets
        )
        columns.append(
            _level(previous.left_from(start_ts, resets))
            if held and not reset_in_hole
            else UsageColumn(UsageColumnKind.GAP)
        )
    return columns


def _sampled_buckets(window: Mapping[str, Any]) -> list[_Bucket]:
    bins = window.get("bins")
    if not isinstance(bins, list):
        return []
    buckets: list[_Bucket] = []
    for item in bins:
        if not isinstance(item, Mapping):
            continue
        start_ts = _number(item.get("start_ts"))
        end_ts = _number(item.get("end_ts"))
        peak = _number(item.get("peak_used_percent"))
        if start_ts is None or end_ts is None or peak is None:
            continue
        low = 0.0 if item.get("exhausted") else 100.0 - peak
        last_used = _number(item.get("last_used_percent"))
        last = low if last_used is None else 100.0 - last_used
        buckets.append(_Bucket(start_ts, end_ts, low, last))
    buckets.sort(key=lambda bucket: bucket.start_ts)
    return buckets


def _real_resets(window: Mapping[str, Any]) -> list[float]:
    """Return when the level really recovered, oldest first."""
    items = window.get("cycles")
    cycles = sorted(
        (
            (start_ts, cycle)
            for cycle in (items if isinstance(items, list) else ())
            if isinstance(cycle, Mapping)
            and (start_ts := _number(cycle.get("cycle_start_ts"))) is not None
        ),
        key=lambda item: item[0],
    )
    resets: list[float] = []
    for (_, previous), (start_ts, current) in pairwise(cycles):
        ended = _number(previous.get("end_used_percent"))
        started = _number(current.get("start_used_percent"))
        if ended is None or started is None:
            continue
        if ended - started >= _MIN_RESET_DROP - _EPSILON:
            resets.append(start_ts)
    return resets


def _first_sample_ts(window: Mapping[str, Any]) -> float | None:
    first = _number(_mapping(window.get("range_stats")).get("first_observed_at"))
    if first is not None:
        return first
    buckets = _sampled_buckets(window)
    return buckets[0].start_ts if buckets else None


# --- now and the future ------------------------------------------------------


def _live_left(window: Mapping[str, Any]) -> float | None:
    """Return the live reading unless its reset has already passed."""
    current = _mapping(window.get("current"))
    if current.get("reset_passed"):
        return None
    remaining = _number(current.get("remaining_percent"))
    if remaining is not None:
        return remaining
    used = _number(current.get("used_percent"))
    return None if used is None else 100.0 - used


def _outlook(window: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Return the core's outlook, which a range that ended in the past lacks."""
    outlook = _mapping(window.get("burn")).get("outlook")
    return outlook if isinstance(outlook, Mapping) else None


def _outlook_ends(outlook: Mapping[str, Any]) -> Iterator[float]:
    """Yield the instants a chart can draw for one outlook.

    An idle window's projected exhaustion is hypothetical and never drawn, so it
    does not stretch the axis.
    """
    keys = ["reset_ts"]
    if outlook.get("state") == "runs_out":
        keys.append("projected_exhaustion_ts")
    for key in keys:
        ts = _number(outlook.get(key))
        if ts is not None:
            yield ts


def _future_columns(
    window: Mapping[str, Any], axis: UsageTimeAxis, live_left: float | None
) -> Iterable[UsageColumn]:
    outlook = _outlook(window) or {}
    state = outlook.get("state")
    reset_ts = _number(outlook.get("reset_ts"))
    if reset_ts is not None and reset_ts <= axis.now_ts:
        reset_ts = None
    empty_ts = _number(outlook.get("projected_exhaustion_ts"))
    used_at_reset = _number(outlook.get("projected_used_at_reset"))

    # The forecast is one straight line from the live reading to this point.
    target: tuple[float, float] | None = None
    if live_left is not None:
        if state == "runs_out" and empty_ts is not None and empty_ts > axis.now_ts:
            target = (empty_ts, 0.0)
        elif state == "lasts" and reset_ts is not None and used_at_reset is not None:
            target = (reset_ts, max(0.0, 100.0 - used_at_reset))
    stop_ts = reset_ts
    if stop_ts is None and state == "runs_out" and target is not None:
        stop_ts = target[0]
    last = -1 if stop_ts is None else axis.column_of(stop_ts)

    for index in range(axis.past_columns, axis.width):
        if index > last:
            yield UsageColumn(UsageColumnKind.BLANK, in_period=False)
        elif index == last and reset_ts is not None:
            yield UsageColumn(UsageColumnKind.RESET)
        elif state == "used_up":
            yield UsageColumn(UsageColumnKind.EMPTY)
        elif target is None or live_left is None:
            yield UsageColumn(UsageColumnKind.BLANK)
        else:
            middle = axis.column_start(index) + axis.step_seconds / 2
            share = (middle - axis.now_ts) / (target[0] - axis.now_ts)
            if share >= 1.0:
                yield UsageColumn(UsageColumnKind.EMPTY)
            else:
                left = live_left + (target[1] - live_left) * share
                yield UsageColumn(UsageColumnKind.FORECAST, left)


def _level(left: float) -> UsageColumn:
    if left <= 0:
        return UsageColumn(UsageColumnKind.EMPTY)
    return UsageColumn(UsageColumnKind.LEVEL, min(left, 100.0))


# --- axis labels -------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _TickStep:
    """Local calendar boundaries every *count* minutes, days, or months."""

    unit: str
    count: int
    seconds: float
    min_label: int

    def boundaries(self, axis: UsageTimeAxis) -> Iterator[tuple[float, str]]:
        """Yield each boundary on the axis with its label.

        Boundaries are walked as local wall-clock times, so a day that is 23 or
        25 hours long still starts at midnight.
        """
        wall = self._floor(
            datetime.fromtimestamp(axis.start_ts, axis.timezone).replace(tzinfo=None)
        )
        while True:
            moment = wall.replace(tzinfo=axis.timezone)
            ts = moment.timestamp()
            if self._exists(wall, ts, axis.timezone):
                if ts >= axis.end_ts:
                    return
                if ts >= axis.start_ts:
                    yield ts, self._label(wall)
            wall = self._next(wall)

    def _floor(self, wall: datetime) -> datetime:
        midnight = wall.replace(hour=0, minute=0, second=0, microsecond=0)
        if self.unit == "minute":
            minutes = wall.hour * 60 + wall.minute
            return midnight + timedelta(minutes=minutes - minutes % self.count)
        if self.unit == "day":
            # Ordinal 1 is a Monday, so seven-day steps start weeks on Monday.
            return midnight - timedelta(days=(wall.toordinal() - 1) % self.count)
        return midnight.replace(month=wall.month - (wall.month - 1) % self.count, day=1)

    def _next(self, wall: datetime) -> datetime:
        if self.unit == "minute":
            return wall + timedelta(minutes=self.count)
        if self.unit == "day":
            return wall + timedelta(days=self.count)
        months = wall.month - 1 + self.count
        return wall.replace(year=wall.year + months // 12, month=months % 12 + 1)

    def _exists(self, wall: datetime, ts: float, timezone: tzinfo) -> bool:
        """Reject clock times a DST change skips; a day always has a start."""
        if self.unit != "minute":
            return True
        return datetime.fromtimestamp(ts, timezone).replace(tzinfo=None) == wall

    def _label(self, wall: datetime) -> str:
        if self.unit == "month":
            return f"{wall:%b %Y}" if wall.month == 1 else f"{wall:%b}"
        if self.unit == "day" and self.count >= 7:
            return f"{wall:%b} {wall.day}"
        if self.unit == "minute" and (wall.hour or wall.minute):
            return f"{wall:%H:%M}"
        return f"{wall:%a} {wall.day}"


# Densest first.
_TICK_STEPS: tuple[_TickStep, ...] = (
    *(
        _TickStep("minute", count, count * 60.0, 5)
        for count in (5, 10, 15, 30, 60, 120, 180, 360, 720)
    ),
    *(_TickStep("day", count, count * 86_400.0, 5) for count in (1, 2, 3, 7, 14)),
    *(_TickStep("month", count, count * 28 * 86_400.0, 3) for count in (1, 2, 3, 6)),
    _TickStep("month", 12, 365 * 86_400.0, 8),
)


def _tick(
    axis: UsageTimeAxis, column: int, label: str, *, is_now: bool = False
) -> _AxisTick | None:
    """Center a label on its column, or return None when it cannot fit."""
    room = axis.width - len(label)
    if room < 0 or not 0 <= column < axis.width:
        return None
    offset = max(0, min(column - len(label) // 2, room))
    return _AxisTick(column, offset, label, is_now)


def _apart(left: _AxisTick, right: _AxisTick) -> bool:
    return right.offset - left.end >= _LABEL_GAP


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


__all__ = [
    "UsageColumn",
    "UsageColumnKind",
    "UsageTimeAxis",
    "UsageTimeline",
    "usage_axis",
    "usage_axis_ticks",
    "usage_column_burn",
    "usage_safe_pace",
    "usage_timeline",
]
