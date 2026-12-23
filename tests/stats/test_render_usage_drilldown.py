"""The printed Usage Drilldown: its large chart, period bars, and page order."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import replace
from io import StringIO
from typing import Any

import pytest
from rich.cells import cell_len
from rich.console import Console
from rich.style import Style
from rich.text import Text

from sase.stats.render import render_usage_stats
from sase.stats.render.usage_charts import usage_forecast_chart, usage_left_style
from sase.stats.render.usage_drilldown_chart import usage_drilldown_chart
from sase.stats.render.usage_timeline import (
    UsageColumnKind,
    usage_axis,
    usage_safe_pace,
    usage_timeline,
)
from sase.stats.usage.models import UsageStatsView
from tests.stats._usage_history_fixtures import (
    CLAUDE_WEEKLY,
    CODEX_WEEKLY,
    DAY,
    HISTORY_NOW,
    HOUR,
    NEW_YORK,
    WEEK,
    history_context,
    history_view,
    history_window,
    session_periods,
)

_WIDTHS = (56, 80, 102, 120, 200)
_ROWS = 10
_LABEL = re.compile(r"now \S+ left|(?:empty|reset) (?:\w{3}|\w{3} \d+) \d\d:\d\d")


def _view(*windows: dict[str, Any], **kwargs: Any) -> UsageStatsView:
    return replace(
        history_view({"claude": list(windows)}, **kwargs), drilldown_provider="claude"
    )


def _print(
    *windows: dict[str, Any], width: int = 102, unicode: bool = True, **kwargs: Any
) -> list[str]:
    console = Console(file=StringIO(), width=width, color_system=None, _environ={})
    ctx = history_context(width, unicode=unicode)
    console.print(render_usage_stats(_view(*windows, **kwargs), ctx))
    output = console.file
    assert isinstance(output, StringIO)
    return output.getvalue().splitlines()


def _chart(
    window: dict[str, Any],
    width: int = 102,
    *,
    color: bool = True,
    unicode: bool = True,
    **kwargs: Any,
) -> tuple[Text, str]:
    """Return the chart's body and the notes under it."""
    ctx = history_context(width, color=color, unicode=unicode)
    panel = usage_drilldown_chart(
        _view(window, **kwargs), window, ctx, provider_id="claude"
    )
    assert isinstance(panel.renderable, Text)
    return panel.renderable, str(panel.subtitle or "")


def _rows(body: Text) -> list[str]:
    """Return the chart rows without their gutter."""
    return [line[5:] for line in body.plain.split("\n")[:_ROWS]]


def _bare_rows(window: dict[str, Any], width: int, **kwargs: Any) -> list[str]:
    """Return the shared chart for the same columns, without labels or a pace."""
    view = _view(window, **kwargs)
    axis = usage_axis(
        [window],
        range_start_ts=view.query.range.start_ts,
        range_end_ts=view.query.range.end_ts,
        now_ts=HISTORY_NOW,
        all_time=False,
        width=width - 9,
        timezone=NEW_YORK,
    )
    assert axis is not None
    chart = usage_forecast_chart(
        usage_timeline(window, axis),
        history_context(width),
        rows=_ROWS,
        fill_style="",
        forecast_style="",
    )
    return [line.plain for line in chart]


def _labels(rows: list[str]) -> list[str]:
    return [match.group() for row in rows for match in _LABEL.finditer(row)]


def _assert_labels_hide_nothing(window: dict[str, Any], width: int) -> list[str]:
    """Check every cell that differs from the shared chart, and return the labels."""
    rows = _rows(_chart(window, width)[0])
    for row, bare in zip(rows, _bare_rows(window, width), strict=True):
        assert len(row) == len(bare) == width - 9
        covered = {old for new, old in zip(row, bare, strict=True) if new != old}
        # Never a level, a reset line, the "now" line, or a dot.
        assert covered <= {" ", "▔", "░"}
        # A label is whole or absent, and never runs into another one.
        assert not re.search(r"[A-Za-z0-9:%<]", _LABEL.sub("", row))
        found = list(_LABEL.finditer(row))
        for left, right in zip(found, found[1:], strict=False):
            assert right.start() - left.end() >= 3
    return _labels(rows)


def _periods(lines: list[str]) -> list[str]:
    """Return the Periods panel's lines without their borders."""
    start = next(index for index, line in enumerate(lines) if " Periods " in line)
    end = next(i for i, line in enumerate(lines[start:], start) if line[0] == "╰")
    return [line[2:-2].rstrip() for line in lines[start + 1 : end]]


# --- page --------------------------------------------------------------------


def test_page_puts_the_chart_before_the_windows_and_periods() -> None:
    view = _view(history_window(CLAUDE_WEEKLY, state="runs_out"))
    view = replace(view, local_activity={"machine": "athena", "totals": {"runs": 4}})
    for width in _WIDTHS:
        console = Console(file=StringIO(), width=width, color_system=None, _environ={})
        console.print(render_usage_stats(view, history_context(width)))
        output = console.file
        assert isinstance(output, StringIO)
        text = output.getvalue()
        titles = (
            "Provider Drilldown",
            "Claude weekly all models · % left",
            "Windows · independent allowances",
            " Periods ",
            "Local Activity",
        )
        positions = [text.index(title) for title in titles]
        assert positions == sorted(positions)
        assert max(cell_len(line) for line in text.splitlines()) == width


def test_samples_counts_readings_not_buckets() -> None:
    window = history_window(CLAUDE_WEEKLY)
    window["range_stats"].update(sample_count=1_683, sampled_bins=55)
    row = next(line for line in _print(window) if "▸ Claude weekly" in line)
    assert [cell.strip() for cell in row.split("│")][-2] == "1683"


# --- chart -------------------------------------------------------------------


@pytest.mark.parametrize("width", _WIDTHS)
def test_chart_names_now_empty_and_reset_at_every_width(width: int) -> None:
    window = history_window(CLAUDE_WEEKLY, state="runs_out")
    labels = _assert_labels_hide_nothing(window, width)
    assert sorted(labels) == ["empty Thu 22:30", "now 52% left", "reset Sat 19:00"]

    body, _ = _chart(window, width)
    lines = body.plain.split("\n")
    assert {len(line) for line in lines} == {width - 4}
    assert [line[:5] for line in lines] == [
        "100% ",
        *["     "] * 4,
        " 50% ",
        *["     "] * 3,
        "  0% ",
        # A blank row, the burn strip, and its caption.
        "     ",
        lines[11][:5],
        "     ",
        "  0% ",
        *["     "] * 3,
    ]
    # The axis sits below the chart, with its ticks pointing at the labels.
    assert set(lines[-2][5:]) == {"─", "┬"}
    tick = lines[-1].index("now") + 1
    assert lines[-2][tick] == "┬"


def test_printed_chart_is_not_cropped() -> None:
    window = history_window(CLAUDE_WEEKLY, state="runs_out")
    for width in _WIDTHS:
        printed = "\n".join(_print(window, width=width))
        for line in _chart(window, width)[0].plain.split("\n"):
            assert f"│ {line} │" in printed


def test_labels_match_the_mockup_positions() -> None:
    window = history_window(CLAUDE_WEEKLY, state="runs_out")
    rows = _rows(_chart(window)[0])
    # Beside the "now" line, before the reset line, and across the empty edge.
    assert "│ now 52% left " in rows[0]
    assert rows[0].endswith(" reset Sat 19:00 ┊")
    start = rows[4].index("empty Thu 22:30")
    hatching = rows[2].index("░", rows[2].index("│"))
    assert start < hatching < start + len("empty Thu 22:30")


def _tight_windows() -> Iterator[dict[str, Any]]:
    """Every way the marks can crowd each other near now."""
    for used_now in (1.0, 48.0, 97.0, 99.6, 100.0):
        periods = (
            ((-107.0, 100.0), (-73.6, 100.0)),
            ((-73.5, 0.0), (0.0, used_now)),
        )
        for resets_in in (0.5, 4.0, 12.0, 30.0, 94.5, 167.0):
            for share in (0.05, 0.5, 0.95):
                yield history_window(
                    periods,
                    state="runs_out",
                    empty_in=resets_in * share,
                    resets_in=resets_in,
                )
            for state in ("lasts", "idle", "used_up", "unknown"):
                yield history_window(periods, state=state, resets_in=resets_in)


@pytest.mark.parametrize("width", (56, 102))
def test_crowded_labels_are_dropped_not_overlapped(width: int) -> None:
    counts = {
        len(_assert_labels_hide_nothing(window, width)) for window in _tight_windows()
    }
    # The sweep covers charts with room for all three labels, and for fewer.
    assert {1, 3} <= counts


def test_labels_a_week_ahead_carry_a_date() -> None:
    window = history_window(
        CLAUDE_WEEKLY, state="lasts", resets_in=200.0, span=30 * DAY
    )
    labels = _labels(_rows(_chart(window, span=30 * DAY)[0]))
    assert labels == ["now 52% left", "reset Dec 31 04:30"]


def test_label_styles_need_no_literal_white() -> None:
    body, _ = _chart(history_window(CLAUDE_WEEKLY, state="runs_out"))
    styles = {
        body.plain[span.start : span.end]: str(span.style)
        for span in body.spans
        if _LABEL.fullmatch(body.plain[span.start : span.end])
    }
    assert styles["now 52% left"] == "bold"
    assert styles["empty Thu 22:30"] == f"bold {usage_left_style(0.0)}"
    # The reset label shares the default style, so it has no span of its own.
    assert "reset Sat 19:00" not in styles


def test_only_the_gutter_and_the_axis_are_dim() -> None:
    body, _ = _chart(history_window(CLAUDE_WEEKLY, state="runs_out"))
    console = Console(width=102, color_system="truecolor", _environ={})

    def style_of(text: str) -> Style:
        return body.get_style_at_offset(console, body.plain.index(text))

    assert style_of("100%").dim
    assert style_of("Sun 20").dim
    for text in ("░", "█", "┊", "│", "now 52%", "empty Thu", "reset Sat"):
        assert not style_of(text).dim, text


def test_safe_pace_runs_from_the_live_level_to_zero_at_the_reset() -> None:
    window = history_window(CLAUDE_WEEKLY, state="runs_out")
    axis = usage_axis(
        [window],
        range_start_ts=HISTORY_NOW - WEEK,
        range_end_ts=HISTORY_NOW,
        now_ts=HISTORY_NOW,
        all_time=False,
        width=93,
        timezone=NEW_YORK,
    )
    assert axis is not None
    pace = usage_safe_pace(window, axis)
    first, *_, last = pace.values()
    assert 51.0 < first < 52.0
    assert 0.0 < last < 1.5
    assert list(pace.values()) == sorted(pace.values(), reverse=True)
    # It always lies above the forecast of an allowance that runs out.
    columns = usage_timeline(window, axis).columns
    assert all(
        columns[column].left < left
        for column, left in pace.items()
        if columns[column].kind is UsageColumnKind.FORECAST
    )

    rows = _rows(_chart(window)[0])
    bare = _bare_rows(window, 102)
    drawn = [
        column
        for row, old in zip(rows, bare, strict=True)
        for column, (glyph, before) in enumerate(zip(row, old, strict=True))
        if glyph != before and glyph in "▁─▔"
    ]
    assert len(drawn) > 10
    assert set(drawn) <= set(pace)
    assert _chart(window)[1] == "─ safe pace"


@pytest.mark.parametrize("state", ["lasts", "idle", "used_up", "unknown", None])
def test_safe_pace_only_appears_when_the_allowance_runs_out(state: str | None) -> None:
    assert _chart(history_window(CLAUDE_WEEKLY, state=state))[1] == ""


def test_no_reset_time_leaves_only_what_the_core_projected() -> None:
    window = history_window(CLAUDE_WEEKLY, state="runs_out", resets_in=None)
    assert sorted(_assert_labels_hide_nothing(window, 102)) == [
        "empty Thu 22:30",
        "now 52% left",
    ]
    assert _chart(window)[1] == ""


def test_passed_reset_is_not_labelled_as_the_current_level() -> None:
    window = history_window(CLAUDE_WEEKLY, state="unknown", resets_in=None)
    window["current"]["reset_passed"] = True
    assert _labels(_rows(_chart(window)[0])) == []


def test_crowded_resets_are_counted_below_the_chart() -> None:
    window = history_window(
        session_periods(21), key="session", period_kind="session", resets_in=2.6
    )
    assert _chart(window)[1] == "20 resets not drawn"
    # A long window name fills the title, but never hides the count.
    window["label"] = "Gemini Models Five Hour Limit Remaining"
    assert any("20 resets not drawn" in line for line in _print(window, width=56))


def test_ascii_chart_is_ascii() -> None:
    window = history_window(CLAUDE_WEEKLY, state="runs_out")
    body, notes = _chart(window, color=False, unicode=False)
    assert body.plain.isascii()
    assert notes == "- safe pace"
    assert len(_labels(_rows(body))) == 3


# --- burn strip --------------------------------------------------------------


def _strip(body: Text) -> list[str]:
    """Return every line between the chart and the axis, with its gutter."""
    return body.plain.split("\n")[_ROWS:-2]


@pytest.mark.parametrize("width", _WIDTHS)
def test_burn_strip_sits_under_the_past_columns_only(width: int) -> None:
    body, _ = _chart(history_window(CLAUDE_WEEKLY, state="runs_out"), width)
    blank, *bars, caption = _strip(body)
    assert blank.strip() == ""
    assert caption.strip() == "burned per column"
    assert re.fullmatch(r" *\d(\.\d)?% ", bars[0][:5])
    assert [bar[:5] for bar in bars[1:]] == ["     ", "  0% "]

    rows = _rows(body)
    now = next(column for column, glyph in enumerate(rows[0]) if glyph == "│")
    reset = rows[-1].index("┊")
    floor = bars[-1][5:]
    # Nothing burned while locked out, and nothing has burned after now.
    assert floor[:reset].strip() == ""
    assert floor[now + 1 :].strip() == ""
    # The steady burn in between has no holes, and the tallest bar nears the top.
    assert " " not in floor[reset + 2 : now + 1]
    assert bars[0][5:].strip()


def _burning(*burned: float) -> dict[str, Any]:
    """Return a window whose last buckets burned exactly these amounts."""
    window = history_window(CODEX_WEEKLY, state="idle", resets_in=None)
    for item in window["bins"]:
        item["burned_percent"] = 0.0
    for item, amount in zip(window["bins"][-len(burned) :], burned, strict=True):
        item["burned_percent"] = amount
    return window


@pytest.mark.parametrize(
    ("burned", "label"),
    [
        (0.004, "0.1%"),
        (0.31, "0.4%"),
        (3.0, "3%"),
        (9.93, "10%"),
        (41.2, "42%"),
        (640.0, "640%"),
        (7_200.0, "8k%"),
    ],
)
def test_burn_scale_ends_just_above_the_tallest_bar(burned: float, label: str) -> None:
    # One column per bucket, so that a bar is exactly one bucket.
    window = _burning(burned, 0.0, burned / 1_000)
    window["range_stats"]["first_observed_at"] = HISTORY_NOW - WEEK
    body, _ = _chart(window, 84 + 9)
    _, *bars, _ = _strip(body)
    assert bars[0][:5] == f"{label:>4} "
    assert {len(bar) for bar in bars} == {84 + 5}
    # Any burn is visible, and none is blank.
    assert bars[-1].endswith(" ▁")
    assert bars[-1][-3] != " "


def test_burn_strip_uses_the_fill_color_and_a_dim_caption() -> None:
    body, _ = _chart(history_window(CLAUDE_WEEKLY, state="runs_out"))
    console = Console(width=102, color_system="truecolor", _environ={})
    fill = body.get_style_at_offset(console, body.plain.index("█"))
    # The last bar cell before the caption belongs to the strip.
    bar = body.plain.rindex("█")
    assert body.plain.index("burned per column") - bar < 102
    assert body.get_style_at_offset(console, bar) == fill
    assert not fill.dim
    caption = body.plain.index("burned per column")
    assert body.get_style_at_offset(console, caption).dim


def test_no_burn_strip_without_the_field_or_without_burn() -> None:
    window = _burning(0.0)
    assert _strip(_chart(window)[0]) == []
    for item in window["bins"]:
        del item["burned_percent"]
    body, _ = _chart(window)
    assert _strip(body) == []
    assert "burned per column" not in body.plain


def test_ascii_burn_strip_is_ascii() -> None:
    window = history_window(CLAUDE_WEEKLY, state="runs_out")
    strip = "".join(_strip(_chart(window, color=False, unicode=False)[0]))
    assert strip.isascii()
    assert "#" in strip


# --- past ranges and missing history -----------------------------------------


def test_range_that_ended_in_the_past_has_no_labels() -> None:
    window = history_window(CLAUDE_WEEKLY, state=None)
    body, notes = _chart(window)
    assert _labels(_rows(body)) == []
    assert "now" not in body.plain
    assert notes == ""
    periods = _periods(_print(window))
    assert periods[1].startswith("Sat 19:00 → range end")


def test_no_history_explains_itself_and_keeps_the_live_numbers() -> None:
    printed = "\n".join(_print(history_window((), state="unknown")))
    assert "The chart starts with the next reading." in printed
    assert "Now: 75% left" in printed
    assert "No periods in this range." in printed


# --- periods -----------------------------------------------------------------


def _cycle(
    start: float, used: float, kind: str = "scheduled", *, peak: float | None = None
) -> dict[str, Any]:
    """Return a five-hour cycle that began *start* hours from now."""
    peak = used if peak is None else peak
    start_ts = HISTORY_NOW + start * HOUR
    end_ts = None if kind == "active" else start_ts + 5 * HOUR
    return {
        "cycle_start_ts": start_ts,
        "actual_reset_ts": end_ts,
        "last_observed_ts": min(HISTORY_NOW, start_ts + 4.9 * HOUR),
        "start_used_percent": 0.0,
        "peak_used_percent": peak,
        "end_used_percent": used,
        "first_exhausted_ts": start_ts + HOUR if peak >= 100 else None,
        "reset_kind": kind,
    }


def _with_cycles(*cycles: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    window = history_window(CODEX_WEEKLY, **kwargs)
    window["cycles"] = list(cycles)
    return window


def test_periods_say_how_each_one_ended_newest_first() -> None:
    window = _with_cycles(
        _cycle(-2, 38.0, "active"),
        _cycle(-7, 100.0),
        _cycle(-12, 30.0, "early_reset"),
        _cycle(-17, 99.6),
        _cycle(-22, 60.0, "inferred_drop"),
        # Running out matters more than how the provider ended it.
        _cycle(-27, 99.0, "early_reset", peak=100.0),
    )
    lines = _periods(_print(window))
    assert lines[0].split() == ["Period", "Used", "Unused", "Ended"]
    cells = [re.split(r"\s{2,}|\s*[█▏▎▍▌▋▊▉]+(?: ─*)?\s*", line) for line in lines[1:]]
    assert [(row[0], row[-2], row[-1]) for row in cells] == [
        # The live reading, so that it agrees with the header.
        ("Tue 18:30 → now", "61% left", "active"),
        ("Tue 13:30 → Tue 18:30", "0% left", "ran out"),
        ("Tue 08:30 → Tue 13:30", "70% left", "reset early"),
        ("Tue 03:30 → Tue 08:30", "<1% left", "reset"),
        ("Mon 22:30 → Tue 03:30", "40% left", "reset"),
        ("Mon 17:30 → Mon 22:30", "0% left", "ran out"),
    ]


@pytest.mark.parametrize("width", _WIDTHS)
def test_period_bars_show_the_share_used(width: int) -> None:
    window = _with_cycles(_cycle(-7, 100.0), _cycle(-12, 50.0), _cycle(-17, 0.4))
    full, half, sliver = _periods(_print(window, width=width))[1:]
    bar = full.count("█")
    assert 10 <= bar <= 60
    assert "─" not in full
    assert abs(half.count("█") - bar / 2) <= 1
    # Every bar and its track end in the same column.
    assert half.rindex("─") == full.rindex("█") == sliver.rindex("─")
    # Even a sliver of use is visible.
    assert re.search("[▏▎]", sliver)


def test_unused_and_older_periods_are_only_counted() -> None:
    used = [_cycle(-5.0 * index, 20.0) for index in range(1, 12)]
    unused = [_cycle(-5.0 * index, 0.0) for index in range(12, 24)]
    lines = _periods(_print(_with_cycles(*used, *unused)))
    assert len(lines) == 1 + 8 + 1
    assert lines[-1] == "+15 older or unused periods"
    assert _periods(_print(_with_cycles(*used)))[-1] == "+3 older periods"
    assert _periods(_print(_with_cycles(*used[:2], unused[0])))[-1] == (
        "+1 unused period"
    )
    assert _periods(_print(_with_cycles(*unused))) == [
        "Nothing was used in this range."
    ]


def test_periods_older_than_a_week_carry_dates() -> None:
    window = _with_cycles(_cycle(-2, 39.0, "active"), _cycle(-24.0 * 16, 40.0))
    lines = _periods(_print(window))
    assert lines[1].startswith("Dec 22 18:30 → now ")
    # Single-digit days stay aligned.
    assert lines[2].startswith("Dec  6 20:30 → Dec  7 01:30 ")
    narrow = _periods(_print(window, width=56))
    assert narrow[0].split() == ["Started", "Used", "Unused", "Ended"]
    assert narrow[2].startswith("Dec  6 20:30  █")
    assert narrow[2].endswith("60% left  reset")


def test_only_the_newest_open_period_is_active() -> None:
    # A second account leaves its last period open forever.
    window = _with_cycles(_cycle(-2, 39.0, "active"), _cycle(-30, 25.0, "active"))
    lines = _periods(_print(window))
    assert lines[1].endswith("active")
    assert lines[2].startswith("Mon 14:30 → Mon 19:24")
    assert lines[2].endswith("75% left")


def test_lowest_reading_is_one_line_under_the_periods() -> None:
    window = history_window(CLAUDE_WEEKLY)
    window["low_neighbours"] = [
        {
            "observed_at": HISTORY_NOW + hours * HOUR,
            "used_percent": used,
            "role": role,
            "roles": [role],
        }
        for hours, used, role in (
            (-74.0, 98.0, "preceding"),
            (-73.6, 99.7, "low"),
            (-73.5, 0.0, "recovery"),
        )
    ]
    lines = _periods(_print(window))
    assert lines[-1] == "Lowest reading: <1% left · 2026-12-19 18:54 EST"
    assert sum("reading" in line for line in lines) == 1


def test_ascii_periods_are_ascii() -> None:
    window = _with_cycles(_cycle(-2, 39.0, "active"), _cycle(-7, 60.0))
    lines = _periods(_print(window, unicode=False))
    assert all(line.isascii() for line in lines)
    assert lines[1].startswith("Tue 18:30 -> now")
