"""Realistic allowance history in the exact shape ``sase-core`` sends.

``history_window`` samples a hand-written usage curve and folds it into the
core's bucket grid, so a 7-day window has 84 buckets and a 30-day one has 120.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sase.stats.ranges import StatsRange
from sase.stats.registry import UsageGroupBy
from sase.stats.render.context import RenderContext
from sase.stats.usage.models import UsageStatsQuery, UsageStatsView
from tests.stats._usage_render_fixtures import usage_burn, usage_view

NEW_YORK = ZoneInfo("America/New_York")
HISTORY_NOW = datetime(2026, 12, 22, 20, 30, tzinfo=NEW_YORK).timestamp()
HOUR = 3_600.0
DAY = 86_400.0
WEEK = 7 * DAY

# One reset period: (hours from now, percent used) points, joined by lines.
Period = tuple[tuple[float, float], ...]

# Locked out until a reset three days ago, then burning steadily.
CLAUDE_WEEKLY: tuple[Period, ...] = (
    ((-107.0, 100.0), (-73.6, 100.0)),
    ((-73.5, 0.0), (-40.0, 20.0), (0.0, 48.0)),
)
CODEX_WEEKLY: tuple[Period, ...] = (
    ((-107.0, 36.0), (-75.6, 54.0)),
    ((-75.5, 0.0), (0.0, 39.0)),
)


def bucket_seconds(span: float) -> float:
    """Return the core's canonical bucket length for a range."""
    steps = (300, 600, 900, 1_800, 3_600, 7_200, 10_800, 21_600, 43_200, 86_400)
    return float(next(step for step in steps if span <= 120 * step))


def _samples(
    periods: Sequence[Period],
    *,
    now_ts: float,
    start_ts: float,
    interval: float,
    silent: Sequence[tuple[float, float]],
) -> list[tuple[float, float]]:
    samples: list[tuple[float, float]] = []
    for period in periods:
        points = [(now_ts + hours * HOUR, used) for hours, used in period]
        times = {ts for ts, _ in points}
        ts = points[0][0]
        while ts < points[-1][0]:
            times.add(ts)
            ts += interval
        for ts in sorted(times):
            hours = (ts - now_ts) / HOUR
            if ts < start_ts or any(low < hours < high for low, high in silent):
                continue
            samples.append((ts, _used_at(points, ts)))
    return samples


def _used_at(points: Sequence[tuple[float, float]], ts: float) -> float:
    for (left_ts, left), (right_ts, right) in zip(points, points[1:], strict=False):
        if ts <= right_ts:
            return left + (right - left) * (ts - left_ts) / (right_ts - left_ts)
    return points[-1][1]


def _bins(
    samples: Sequence[tuple[float, float]], *, start_ts: float, end_ts: float
) -> list[dict[str, Any]]:
    step = bucket_seconds(end_ts - start_ts)
    bins: list[dict[str, Any]] = []
    bin_start, index = start_ts, 0
    while bin_start < end_ts:
        bin_end = min(bin_start + step, end_ts)
        used: list[float] = []
        burned = 0.0
        while index < len(samples) and (
            samples[index][0] < bin_end or bin_end == end_ts
        ):
            used.append(samples[index][1])
            if index:
                # A rise belongs to its later reading; a fall is a reset.
                burned += max(0.0, samples[index][1] - samples[index - 1][1])
            index += 1
        bins.append(
            {
                "start_ts": bin_start,
                "end_ts": bin_end,
                "sample_count": len(used),
                "peak_used_percent": max(used) if used else None,
                "low_remaining_percent": 100.0 - max(used) if used else None,
                "min_used_percent": min(used) if used else None,
                "last_used_percent": used[-1] if used else None,
                "reset_count": 0,
                "burned_percent": burned,
                "exhausted": bool(used) and max(used) >= 100.0,
                "pre_history": not used and not index,
            }
        )
        bin_start = bin_end
    return bins


def _coarsened(bins: list[dict[str, Any]], budget: int) -> dict[str, Any]:
    size = -(-len(bins) // budget)
    merged: list[dict[str, Any]] = []
    for start in range(0, len(bins), size):
        chunk = bins[start : start + size]
        peaks = [
            item["peak_used_percent"]
            for item in chunk
            if item["peak_used_percent"] is not None
        ]
        merged.append(
            {
                **chunk[-1],
                "start_ts": chunk[0]["start_ts"],
                "sample_count": sum(item["sample_count"] for item in chunk),
                "peak_used_percent": max(peaks, default=None),
                "reset_count": sum(item["reset_count"] for item in chunk),
                "burned_percent": sum(item["burned_percent"] for item in chunk),
                "exhausted": any(item["exhausted"] for item in chunk),
            }
        )
    return {
        "step_seconds": bins[0]["end_ts"] - bins[0]["start_ts"],
        "sampled_bins": sum(item["sample_count"] > 0 for item in merged),
        "total_bins": len(merged),
        "bins": merged,
    }


def _cycles(periods: Sequence[Period], *, now_ts: float) -> list[dict[str, Any]]:
    cycles: list[dict[str, Any]] = []
    for index, period in enumerate(periods):
        following = periods[index + 1] if index + 1 < len(periods) else None
        reset_ts = now_ts + following[0][0] * HOUR if following else None
        used = [value for _, value in period]
        exhausted = [hours for hours, value in period if value >= 100.0]
        cycles.append(
            {
                "cycle_start_ts": now_ts + period[0][0] * HOUR,
                "expected_reset_ts": reset_ts,
                "actual_reset_ts": reset_ts,
                "first_observed_ts": now_ts + period[0][0] * HOUR,
                "last_observed_ts": now_ts + period[-1][0] * HOUR,
                "sample_count": 100,
                "start_used_percent": used[0],
                "peak_used_percent": max(used),
                "end_used_percent": used[-1],
                "burned_pp": used[-1] - used[0],
                "first_exhausted_ts": (
                    now_ts + exhausted[0] * HOUR if exhausted else None
                ),
                "max_jump_pp": 1.0,
                "reset_kind": "scheduled" if following else "active",
            }
        )
    # The core lists the newest period first.
    return cycles[::-1]


def history_window(
    periods: Sequence[Period],
    *,
    key: str = "weekly",
    label: str = "Claude weekly all models",
    period_kind: str = "weekly",
    state: str | None = "lasts",
    resets_in: float | None = 94.5,
    empty_in: float | None = None,
    used_at_reset: float | None = None,
    span: float = WEEK,
    now_ts: float = HISTORY_NOW,
    silent: Sequence[tuple[float, float]] = (),
) -> dict[str, Any]:
    """Return one window; hours are relative to *now_ts*, the end of the range.

    A *state* of None drops the outlook, as the core does for a past range. No
    *periods* is an allowance with a live reading and no history yet.
    """
    start_ts = now_ts - span
    interval = min(bucket_seconds(span) / 4, 1_800.0)
    samples = _samples(
        periods, now_ts=now_ts, start_ts=start_ts, interval=interval, silent=silent
    )
    bins = _bins(samples, start_ts=start_ts, end_ts=now_ts)
    used_now = periods[-1][-1][1] if periods else 25.0
    peak = max((used for _, used in samples), default=None)
    reset_ts = None if resets_in is None else now_ts + resets_in * HOUR
    if state == "runs_out" and empty_in is None:
        empty_in = 50.0
    if state == "lasts" and used_at_reset is None:
        used_at_reset = min(99.0, used_now + 20.0)
    burn = usage_burn(state or "unknown", now_ts=now_ts)
    burn["outlook"] = state and {
        **burn["outlook"],
        "projected_exhaustion_ts": (
            None if empty_in is None else now_ts + empty_in * HOUR
        ),
        "projected_used_at_reset": 100.0 if state == "runs_out" else used_at_reset,
        "reset_ts": reset_ts,
    }
    cycles = _cycles(periods, now_ts=now_ts)
    return {
        "key": key,
        "label": label,
        "period_kind": period_kind,
        "weekly_all": period_kind == "weekly",
        "current": {
            "key": key,
            "label": label,
            "used_percent": used_now,
            "remaining_percent": 100.0 - used_now,
            "reset_passed": False,
            "resets_at": reset_ts,
            "observed_at": now_ts - 75.0,
        },
        "range_stats": {
            "low_remaining_percent": None if peak is None else 100.0 - peak,
            "low_observed_at": samples[0][0] if samples else None,
            "peak_used_percent": peak,
            "burned_pp": sum(item["burned_percent"] for item in bins),
            "window_equivalents": 0.5,
            "reset_count": max(0, len(cycles) - 1),
            "cap_hit_count": sum(
                cycle["first_exhausted_ts"] is not None for cycle in cycles
            ),
            "anomaly_count": 0,
            "sampled_bins": sum(item["sample_count"] > 0 for item in bins),
            "total_bins": len(bins),
            "sample_count": len(samples),
            "first_observed_at": samples[0][0] if samples else None,
        },
        "bins": bins,
        "bin_variants": {
            str(budget): _coarsened(bins, budget) for budget in (120, 60, 30, 15)
        },
        "cycles": cycles,
        "low_neighbours": [],
        "events": [],
        "burn": burn,
    }


def history_view(
    providers: dict[str, list[dict[str, Any]]],
    *,
    span: float = WEEK,
    end_ts: float = HISTORY_NOW,
    now_ts: float = HISTORY_NOW,
    all_time: bool = False,
    group_by: UsageGroupBy = "all",
    **overrides: Any,
) -> UsageStatsView:
    """Return an Overview of *providers*, each a list of windows."""
    start_ts = 0 if all_time else int(end_ts - span)
    query = UsageStatsQuery(
        range=StatsRange(start_ts, int(end_ts), "test", "Test range"),
        group_by=group_by,
    )
    return replace(
        usage_view(),
        query=query,
        group_by=group_by,
        providers=tuple(
            {
                "provider": name,
                "has_history": any(window["cycles"] for window in windows),
                "headline_window_key": windows[0]["key"] if windows else None,
                "windows": windows,
                "events": [],
            }
            for name, windows in providers.items()
        ),
        generated_at=datetime.fromtimestamp(now_ts, NEW_YORK).isoformat(),
        timezone="America/New_York",
        **overrides,
    )


def history_context(
    width: int = 102, *, color: bool = True, unicode: bool = True
) -> RenderContext:
    return RenderContext(
        width=width,
        color=color,
        unicode=unicode,
        now=datetime.fromtimestamp(HISTORY_NOW, NEW_YORK),
        timezone=NEW_YORK,
        machine="athena",
    )


def session_periods(
    count: int, *, used: float = 40.0, hours: float = 5.0
) -> tuple[Period, ...]:
    """Return *count* back-to-back short periods that each burn *used* percent."""
    return tuple(
        (
            (-hours * (count - index), 0.0),
            (-hours * (count - index - 1) - 0.01 * (index + 1 < count), used),
        )
        for index in range(count)
    )
