"""The shared time axis and the meaning of every chart column."""

from __future__ import annotations

import math
import re
from datetime import datetime
from itertools import pairwise
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from sase.stats.render.usage_timeline import (
    UsageColumnKind as Kind,
    UsageTimeAxis,
    UsageTimeline,
    usage_axis,
    usage_axis_ticks,
    usage_column_burn,
    usage_timeline,
)
from tests.stats._usage_history_fixtures import (
    CLAUDE_WEEKLY,
    CODEX_WEEKLY,
    DAY,
    HISTORY_NOW,
    HOUR,
    NEW_YORK,
    WEEK,
    history_window,
    session_periods,
)

_MARKS = {
    Kind.LEVEL: "#",
    Kind.FORECAST: "+",
    Kind.EMPTY: "x",
    Kind.RESET: ":",
    Kind.GAP: ".",
    Kind.BLANK: " ",
}


def _axis(
    *windows: dict[str, Any],
    width: int = 48,
    span: float = WEEK,
    end_ts: float = HISTORY_NOW,
    all_time: bool = False,
    timezone: ZoneInfo = NEW_YORK,
) -> UsageTimeAxis:
    axis = usage_axis(
        windows,
        range_start_ts=0.0 if all_time else end_ts - span,
        range_end_ts=end_ts,
        now_ts=HISTORY_NOW,
        all_time=all_time,
        width=width,
        timezone=timezone,
    )
    assert axis is not None
    return axis


def _marks(timeline: UsageTimeline) -> str:
    return "".join(_MARKS[column.kind] for column in timeline.columns)


def _chart(window: dict[str, Any], **axis: Any) -> str:
    return _marks(usage_timeline(window, _axis(window, **axis)))


def _hourly(*periods: Any, **window: Any) -> str:
    """Chart ten hours at one column per half hour, without a future."""
    window.setdefault("resets_in", None)
    window.setdefault("state", "idle")
    return _chart(
        history_window(periods, span=10 * HOUR, **window), width=20, span=10 * HOUR
    )


# --- axis --------------------------------------------------------------------


@pytest.mark.parametrize("width", [2, 3, 16, 48, 200])
def test_axis_uses_the_shortest_columns_that_fit_with_an_edge_on_now(
    width: int,
) -> None:
    window = history_window(CLAUDE_WEEKLY, resets_in=94.5)
    axis = _axis(window, width=width)
    past, future = 107.0 * HOUR, 94.5 * HOUR
    assert axis.width == width
    assert axis.column_start(axis.past_columns) == HISTORY_NOW
    assert axis.start_ts <= HISTORY_NOW - past + 1
    assert axis.end_ts >= HISTORY_NOW + future - 1
    shorter = axis.step_seconds * 0.999
    assert math.ceil(past / shorter) + math.ceil(future / shorter) > width


def test_past_starts_at_the_range_or_the_first_sample() -> None:
    window = history_window(CLAUDE_WEEKLY, state="idle", resets_in=None)
    assert _axis(window).start_ts == pytest.approx(HISTORY_NOW - 107 * HOUR)
    day = history_window(CLAUDE_WEEKLY, state="idle", resets_in=None, span=DAY)
    assert _axis(day, span=DAY).start_ts == pytest.approx(HISTORY_NOW - DAY)


def test_future_reaches_the_last_event_within_one_range_length() -> None:
    near = history_window(CODEX_WEEKLY, resets_in=20.0, span=DAY)
    far = history_window(CODEX_WEEKLY, resets_in=90.0, span=DAY)
    assert _axis(far, span=DAY).future_columns == 0
    both = _axis(near, far, span=DAY)
    assert both.end_ts == pytest.approx(HISTORY_NOW + 20 * HOUR, abs=both.step_seconds)
    # A run-out counts too, but an idle window's hypothetical one does not.
    runs_out = history_window(
        CODEX_WEEKLY, state="runs_out", empty_in=12.0, resets_in=90.0, span=DAY
    )
    assert _axis(runs_out, span=DAY).future_columns > 0
    idle = history_window(
        CODEX_WEEKLY, state="idle", empty_in=12.0, resets_in=90.0, span=DAY
    )
    assert _axis(idle, span=DAY).future_columns == 0


def test_all_time_reaches_as_far_ahead_as_the_retained_history() -> None:
    inside = history_window(CODEX_WEEKLY, resets_in=100.0)
    outside = history_window(CODEX_WEEKLY, resets_in=120.0)
    assert _axis(inside, all_time=True).future_columns > 0
    assert _axis(outside, all_time=True).future_columns == 0


def test_past_range_has_neither_now_nor_a_future() -> None:
    end_ts = HISTORY_NOW - 2 * DAY
    window = history_window(CODEX_WEEKLY, state=None, now_ts=end_ts)
    axis = _axis(window, end_ts=end_ts)
    timeline = usage_timeline(window, axis)
    assert (axis.live, axis.now_column, axis.future_columns) == (False, None, 0)
    assert axis.end_ts == end_ts
    assert timeline.now_column is None
    assert "+" not in _marks(timeline)
    assert all(not tick.is_now for tick in usage_axis_ticks(axis))
    # The last column is history, not today's live reading.
    window["current"]["remaining_percent"] = 3.0
    assert usage_timeline(window, axis).columns[-1].left > 50


def test_no_samples_means_no_axis() -> None:
    assert (
        usage_axis(
            [history_window(())],
            range_start_ts=0.0,
            range_end_ts=HISTORY_NOW,
            now_ts=HISTORY_NOW,
            all_time=True,
            width=48,
            timezone=NEW_YORK,
        )
        is None
    )


def test_an_event_on_the_last_edge_still_has_a_column() -> None:
    window = history_window(CLAUDE_WEEKLY, resets_in=94.5)
    for width in range(2, 220):
        axis = _axis(window, width=width)
        reset = axis.column_of(HISTORY_NOW + 94.5 * HOUR)
        assert axis.past_columns <= reset < width
        assert _marks(usage_timeline(window, axis))[reset] == ":"


# --- past columns ------------------------------------------------------------


def test_lockout_reset_and_level() -> None:
    marks = _chart(history_window(CLAUDE_WEEKLY, state="idle", resets_in=None))
    lockout, period = marks.split(":")
    assert set(lockout) == {"x"}
    assert set(period) == {"#"}


@pytest.mark.parametrize("width", [27, 48, 97, 150, 229])
def test_a_bucket_split_by_a_reset_never_leaks_the_old_period(width: int) -> None:
    # Wide pages have columns shorter than a two-hour bucket.
    window = history_window(CLAUDE_WEEKLY, state="idle", resets_in=None)
    timeline = usage_timeline(window, _axis(window, width=width))
    marks = _marks(timeline)
    after = timeline.columns[marks.index(":") + 1]
    assert after.kind is Kind.LEVEL
    assert after.left > 90


def test_a_short_lockout_survives_wide_columns() -> None:
    marks = _hourly(((-10.0, 100.0), (-9.9, 60.0), (0.0, 60.0)))
    assert marks == "x" + "#" * 19


def test_column_shows_the_lowest_level_it_contains() -> None:
    window = history_window(
        (((-10.0, 0.0), (0.0, 80.0)),), state="idle", resets_in=None, span=10 * HOUR
    )
    axis = _axis(window, width=5, span=10 * HOUR)
    lefts = [column.left for column in usage_timeline(window, axis).columns]
    assert lefts == pytest.approx([84, 68, 52, 36, 20], abs=1.5)


def test_sliding_resets_of_an_idle_window_are_not_resets() -> None:
    window = history_window(session_periods(2, used=0.0), state="idle", resets_in=None)
    assert ":" not in _chart(window, width=20)
    real = history_window(session_periods(2, used=1.0), state="idle", resets_in=None)
    assert _chart(real, width=20).count(":") == 1


def test_crowded_resets_become_a_count() -> None:
    window = history_window(
        session_periods(21), period_kind="session", state="idle", resets_in=None
    )
    crowded = usage_timeline(window, _axis(window, width=159))
    assert (crowded.hidden_resets, ":" in _marks(crowded)) == (20, False)
    roomy = usage_timeline(window, _axis(window, width=160))
    assert (roomy.hidden_resets, _marks(roomy).count(":")) == (0, 20)


def test_short_holes_hold_the_level_and_long_ones_are_dots() -> None:
    curve = ((-10.0, 40.0), (0.0, 40.0))
    # Ten-hour ranges have five-minute buckets.
    assert _hourly(curve, silent=((-5.3, -5.05),)) == "#" * 20
    marks = _hourly(curve, silent=((-6.01, -4.0),))
    assert marks == "#" * 8 + "." * 4 + "#" * 8
    window = history_window(
        (curve,), state="idle", resets_in=None, span=HOUR, silent=((-0.5, -0.26),)
    )
    assert _chart(window, width=60, span=HOUR) == "#" * 60


def test_a_held_level_does_not_outlive_a_reset_inside_the_hole() -> None:
    window = history_window(
        (((-1.0, 100.0), (-0.5, 100.0)), ((-0.4, 0.0), (0.0, 5.0))),
        state="idle",
        resets_in=None,
        span=HOUR,
        silent=((-0.5, -0.26),),
    )
    marks = _chart(window, width=60, span=HOUR)
    before, after = marks.split(":")
    assert set(before) == {"x"}
    assert "x" not in after


def test_blank_before_the_first_sample_of_a_younger_window() -> None:
    old = history_window(CODEX_WEEKLY, state="idle", resets_in=None)
    young = history_window((((-20.0, 5.0), (0.0, 9.0)),), state="idle", resets_in=None)
    timeline = usage_timeline(young, _axis(old, young))
    marks = _marks(timeline)
    assert marks.strip() == "#" * marks.count("#")
    assert marks.startswith(" " * 30)
    assert not timeline.columns[0].in_period


def test_last_past_column_is_the_live_reading() -> None:
    window = history_window(CODEX_WEEKLY)
    window["current"]["remaining_percent"] = 12.0
    axis = _axis(window)
    assert axis.now_column is not None
    assert usage_timeline(window, axis).columns[axis.now_column].left == 12.0
    # A reading from before a reset says nothing about the new period.
    window["current"]["reset_passed"] = True
    assert usage_timeline(window, axis).columns[axis.now_column].left > 55


def test_a_window_without_history_shows_its_live_reading_and_reset() -> None:
    seen = history_window(CODEX_WEEKLY)
    unseen = history_window((), state="unknown", resets_in=48.0)
    axis = _axis(seen, unseen)
    marks = _marks(usage_timeline(unseen, axis))
    assert marks.replace(" ", "") == "#:"
    assert marks.index("#") == axis.now_column


# --- future columns ----------------------------------------------------------


def _future(**window: Any) -> str:
    built = history_window(CODEX_WEEKLY, **window)
    # A second window pins the axis so that the first may end early.
    axis = _axis(built, history_window(CODEX_WEEKLY, resets_in=120.0))
    return _marks(usage_timeline(built, axis))[axis.past_columns :]


@pytest.mark.parametrize(
    ("window", "expected"),
    [
        ({"state": "runs_out", "empty_in": 50.0}, r"\++x+: +"),
        ({"state": "runs_out", "empty_in": 50.0, "resets_in": None}, r"\++x? +"),
        ({"state": "lasts"}, r"\++: +"),
        ({"state": "used_up"}, r"x+: +"),
        ({"state": "used_up", "resets_in": None}, r" +"),
        ({"state": "idle"}, r" +: +"),
        ({"state": "unknown"}, r" +: +"),
        ({"state": "unknown", "resets_in": None}, r" +"),
        # A forecast beyond the axis runs off its edge.
        ({"state": "lasts", "resets_in": 400.0}, r"\++"),
    ],
)
def test_future_follows_the_outlook(window: dict[str, Any], expected: str) -> None:
    assert re.fullmatch(expected, _future(**window))


def test_forecast_is_a_straight_line_between_core_points() -> None:
    window = history_window(CODEX_WEEKLY, resets_in=100.0, used_at_reset=79.0)
    axis = _axis(window)
    lefts = [
        column.left
        for column in usage_timeline(window, axis).columns
        if column.kind is Kind.FORECAST
    ]
    drops = [left - right for left, right in pairwise(lefts)]
    assert drops == pytest.approx([drops[0]] * len(drops))
    # Columns read their midpoint, so the line starts half a step below now.
    assert lefts[0] == pytest.approx(61.0 - drops[0] / 2)
    assert lefts[-1] == pytest.approx(21.0, abs=2 * drops[0])


# --- burn per column ---------------------------------------------------------


@pytest.mark.parametrize("width", [2, 16, 48, 97, 250])
@pytest.mark.parametrize("span", [DAY, WEEK, 30 * DAY])
@pytest.mark.parametrize("all_time", [False, True])
def test_burn_columns_add_up_to_the_range_total(
    width: int, span: float, all_time: bool
) -> None:
    # Both more and fewer columns than the 84 to 120 buckets.
    for window in (
        history_window(CLAUDE_WEEKLY, span=span),
        history_window(CODEX_WEEKLY, state="idle", resets_in=None, span=span),
        history_window(session_periods(20), span=span, silent=((-52.0, -40.0),)),
    ):
        axis = _axis(window, width=width, span=span, all_time=all_time)
        burned = usage_column_burn(window, axis)
        assert len(burned) == axis.past_columns
        assert min(burned) >= 0.0
        total = window["range_stats"]["burned_pp"]
        assert total > 1.0
        assert sum(burned) == pytest.approx(total)


def _burn_axis(columns: int) -> UsageTimeAxis:
    """Return *columns* past columns of one hour each."""
    return UsageTimeAxis(HISTORY_NOW, HOUR, columns, 0, True, NEW_YORK)


def _burn_window(*buckets: tuple[float, float, float | None]) -> dict[str, Any]:
    """Return buckets of (start hour, end hour, burn), relative to now."""
    return {
        "bins": [
            {
                "start_ts": HISTORY_NOW + start * HOUR,
                "end_ts": HISTORY_NOW + end * HOUR,
                "burned_percent": burned,
            }
            for start, end, burned in buckets
        ]
    }


def test_a_bucket_is_split_by_the_time_it_shares_with_each_column() -> None:
    window = _burn_window((-4.0, -1.5, 5.0), (-1.5, 0.0, 3.0))
    assert usage_column_burn(window, _burn_axis(4)) == pytest.approx(
        (2.0, 2.0, 1.0 + 1.0, 2.0)
    )


def test_burn_past_the_ends_of_the_axis_stays_in_its_outer_columns() -> None:
    # The axis starts at the first reading, inside the first bucket.
    window = _burn_window((-9.0, -2.0, 4.0), (-1.0, 0.5, 2.0), (0.5, 1.0, 1.0))
    assert usage_column_burn(window, _burn_axis(3)) == pytest.approx((4.0, 0.0, 3.0))


def test_no_burn_columns_without_the_field_or_without_burn() -> None:
    window = history_window(CLAUDE_WEEKLY)
    axis = _axis(window)
    for item in window["bins"]:
        item["burned_percent"] = 0.0
    assert usage_column_burn(window, axis) == ()
    for item in window["bins"]:
        del item["burned_percent"]
    assert usage_column_burn(window, axis) == ()
    assert usage_column_burn({**window, "bins": None}, axis) == ()
    assert usage_column_burn(_burn_window((-1.0, 0.0, None)), axis) == ()


# --- axis labels -------------------------------------------------------------


def _labels(axis: UsageTimeAxis) -> list[str]:
    ticks = usage_axis_ticks(axis)
    for left, right in pairwise(ticks):
        assert right.offset - left.end >= 2
    for tick in ticks:
        assert 0 <= tick.offset <= tick.column < tick.end <= axis.width
    return [tick.label for tick in ticks]


@pytest.mark.parametrize(
    ("span", "expected"),
    [
        (HOUR, ["19:30", "19:45", "20:00", "20:15", "now"]),
        (DAY, ["Tue 22", "06:00", "12:00", "now"]),
        (WEEK, ["Thu 17", "Sat 19", "Mon 21", "now"]),
        (30 * DAY, ["Nov 23", "Nov 30", "Dec 7", "Dec 14", "now"]),
        (90 * DAY, ["Oct", "Nov", "Dec", "now"]),
    ],
)
def test_labels_fall_on_calendar_boundaries(span: float, expected: list[str]) -> None:
    window = history_window(
        (((-span / HOUR, 0.0), (0.0, 50.0)),), state="idle", resets_in=None, span=span
    )
    assert _labels(_axis(window, span=span)) == expected


@pytest.mark.parametrize("span", [HOUR, DAY, WEEK, 30 * DAY, 90 * DAY, 800 * DAY])
def test_labels_never_touch_at_any_width(span: float) -> None:
    for width in (1, 2, 5, 9, *range(16, 200, 3)):
        _labels(UsageTimeAxis(HISTORY_NOW, span / width, width, 0, True, NEW_YORK))


def test_a_january_tick_names_its_year() -> None:
    now = datetime(2027, 3, 20, tzinfo=NEW_YORK).timestamp()
    axis = UsageTimeAxis(now, 120 * DAY / 48, 48, 0, False, NEW_YORK)
    assert _labels(axis) == ["Dec", "Jan 2027", "Feb", "Mar"]


@pytest.mark.parametrize(
    ("day", "hours", "missing"),
    [
        # Clocks jump from 02:00 to 03:00, so this day has 23 hours.
        (datetime(2026, 3, 8, tzinfo=NEW_YORK), 23, "02:00"),
        # Clocks repeat 01:00, so this one has 25.
        (datetime(2026, 11, 1, tzinfo=NEW_YORK), 25, None),
    ],
)
def test_labels_stay_on_the_local_clock_across_a_dst_change(
    day: datetime, hours: int, missing: str | None
) -> None:
    end = day.replace(day=day.day + 1).timestamp()
    assert end - day.timestamp() == hours * HOUR
    # Ten columns an hour is enough to label every hour.
    axis = UsageTimeAxis(end, HOUR / 10, hours * 10, 0, False, NEW_YORK)
    ticks = usage_axis_ticks(axis)
    assert len({tick.label for tick in ticks}) == len(ticks)
    assert (missing not in {tick.label for tick in ticks}) or missing is None
    for tick in ticks:
        wall = datetime.fromtimestamp(axis.column_start(tick.column), NEW_YORK)
        expected = "00:00" if tick.label.startswith(f"{day:%a}") else tick.label
        assert f"{wall:%H:%M}" == expected
    # Whole days still start at midnight on both sides of the change.
    week = UsageTimeAxis(end + 3 * DAY, 7 * DAY / 70, 70, 0, False, NEW_YORK)
    for tick in usage_axis_ticks(week):
        midnight = datetime.fromtimestamp(
            week.column_start(tick.column) + week.step_seconds, NEW_YORK
        )
        assert f"{midnight:%a} {midnight.day}" == tick.label
