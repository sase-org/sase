"""The printed Usage Overview: layout, charts, and what each line says."""

from __future__ import annotations

import re
from collections.abc import Iterable
from io import StringIO
from typing import Any

import pytest
from rich.cells import cell_len
from rich.console import Console

from sase.stats.render import render_usage_stats
from sase.stats.render.usage_charts import usage_forecast_chart
from sase.stats.render.usage_timeline import usage_axis, usage_timeline
from sase.stats.usage.models import UsageStatsView
from tests.stats._usage_history_fixtures import (
    CLAUDE_WEEKLY,
    CODEX_WEEKLY,
    DAY,
    HISTORY_NOW,
    NEW_YORK,
    WEEK,
    history_context,
    history_view,
    history_window,
    session_periods,
)

_LEGEND = "% left █ seen ███ forecast ┊ reset ░ empty"


def _console(width: int, *, color: bool = False) -> Console:
    return Console(
        file=StringIO(),
        width=width,
        color_system="truecolor" if color else None,
        force_terminal=color,
        _environ={},
    )


def _print(
    view: UsageStatsView,
    width: int = 102,
    *,
    unicode: bool = True,
    selected: str | None = None,
) -> list[str]:
    console = _console(width)
    ctx = history_context(width, unicode=unicode)
    console.print(render_usage_stats(view, ctx, selected_provider=selected))
    output = console.file
    assert isinstance(output, StringIO)
    return output.getvalue().splitlines()


def _fleet() -> UsageStatsView:
    """Every kind of row at once: lockout, forecast, idle, crowded, and young."""
    return history_view(
        {
            "claude": [history_window(CLAUDE_WEEKLY, state="runs_out")],
            "codex": [history_window(CODEX_WEEKLY, label="Codex", resets_in=92.0)],
            "agy": [
                history_window(
                    session_periods(21),
                    key="gemini-5h",
                    label="Gemini Models Five Hour Limit Remaining",
                    period_kind="session",
                    resets_in=2.6,
                )
            ],
            "muse": [
                history_window(
                    (((-60.0, 1.0), (0.0, 6.0)),), state="idle", resets_in=118.0
                )
            ],
            "grok": [history_window((), state="unknown", resets_in=41.0)],
        }
    )


def _rule(lines: Iterable[str]) -> tuple[int, int]:
    """Return where the printed axis starts, and how wide it is."""
    for line in lines:
        match = re.search(r"[─┬]{16,}|[-+]{16,}", line)
        if match and "╭" not in line and "╰" not in line:
            return match.start(), len(match.group())
    raise AssertionError("no axis was printed")


def _expected_charts(view: UsageStatsView, width: int) -> list[list[str]]:
    windows = [window for provider in view.providers for window in provider["windows"]]
    axis = usage_axis(
        windows,
        range_start_ts=view.query.range.start_ts,
        range_end_ts=view.query.range.end_ts,
        now_ts=HISTORY_NOW,
        all_time=False,
        width=width,
        timezone=NEW_YORK,
    )
    assert axis is not None
    return [
        [
            line.plain
            for line in usage_forecast_chart(
                usage_timeline(window, axis),
                history_context(),
                rows=4,
                fill_style="",
                forecast_style="",
            )
        ]
        for window in windows
    ]


def _cells(line: str, start: int, width: int) -> str:
    """Slice *line* by terminal cells, since provider badges are two wide."""
    position, picked = 0, ""
    for char in line:
        if start <= position < start + width:
            picked += char
        position += cell_len(char)
    return picked.ljust(width)


# Split so that parallel test workers can share the sweep.
@pytest.mark.parametrize(
    "widths", [range(first, min(first + 52, 263)) for first in range(56, 263, 52)]
)
def test_every_chart_is_complete_at_every_width(widths: range) -> None:
    view = _fleet()
    for width in widths:
        lines = _print(view, width, selected="claude")
        assert max(cell_len(line) for line in lines) <= width
        start, chart_width = _rule(lines)
        printed = [_cells(line, start, chart_width) for line in lines]
        for chart in _expected_charts(view, chart_width):
            assert any(
                printed[index : index + 4] == chart for index in range(len(printed))
            ), (width, chart)
        # The axis names now, above the column just before it.
        labels = printed[next(i for i, line in enumerate(printed) if "┬" in line) - 1]
        assert "now" in labels


def test_admin_center_width_gives_the_chart_about_48_columns() -> None:
    _, width = _rule(_print(_fleet(), 102))
    assert 46 <= width <= 50


def test_page_order_puts_the_charts_before_the_cards() -> None:
    text = "\n".join(_print(_fleet()))
    order = [
        "Usage ·",
        "allowance history",
        "Allowance",
        "now",
        "claude",
        "Tightest Now",
        "Burn rate: share",
    ]
    positions = [text.index(item) for item in order]
    assert positions == sorted(positions)


def test_each_row_is_five_lines() -> None:
    lines = _print(_fleet())
    names = [
        next(index for index, line in enumerate(lines) if name in line)
        for name in ("claude", "codex", "agy", "muse", "grok")
    ]
    assert [right - left for left, right in zip(names, names[1:], strict=False)] == [
        5,
        5,
        5,
        5,
    ]


def test_columns_say_what_is_left_and_when_it_resets() -> None:
    lines = _print(_fleet(), 150)
    row = next(index for index, line in enumerate(lines) if "claude" in line)
    assert "52% left" in lines[row]
    assert lines[row].rstrip().endswith("empty in 2.1d")
    assert "low 0%" in lines[row + 1]
    assert "Claude weekly all models" in lines[row + 1]
    assert "resets Sat 19:00 · 3.9d" in lines[row + 2]


def test_a_distant_reset_is_dated_and_an_unknown_one_says_so() -> None:
    view = history_view(
        {
            "codex": [history_window(CODEX_WEEKLY, resets_in=24.0 * 9)],
            "claude": [history_window(CODEX_WEEKLY, state="idle", resets_in=None)],
        }
    )
    text = "\n".join(_print(view, 150))
    assert "resets Dec 31 20:30 · 9d" in text
    assert "no reset time" in text


def test_narrow_cells_drop_the_countdown_and_mark_cut_names() -> None:
    text = "\n".join(_print(_fleet(), 80))
    assert "resets Sat 19:00 " in text
    assert "resets Sat 19:00 ·" not in text
    assert "Gemini Models Five …" in text


def test_crowded_resets_are_counted_under_the_low() -> None:
    lines = _print(_fleet())
    row = next(index for index, line in enumerate(lines) if "agy" in line)
    assert "low 60%" in lines[row + 1]
    assert "20 resets" in lines[row + 2]


def test_legend_is_in_the_header_or_the_footer_but_never_both() -> None:
    wide = _print(_fleet(), 110)
    header = next(line for line in wide if "Allowance" in line)
    assert f"Trend {_LEGEND}" in header
    assert "\n".join(wide).count("forecast") == 1
    narrow = _print(_fleet(), 84)
    assert "forecast" not in next(line for line in narrow if "Allowance" in line)
    assert _LEGEND in " ".join(line.strip() for line in narrow[-5:])
    for lines in (wide, narrow):
        assert "dots are missing samples" in " ".join(lines[-5:])


def test_below_76_columns_each_window_is_stacked() -> None:
    assert any("Allowance" in line for line in _print(_fleet(), 76))
    lines = _print(_fleet(), 75)
    assert not any("Allowance" in line for line in lines)
    assert _rule(lines) == (0, 75)
    row = next(index for index, line in enumerate(lines) if "claude" in line)
    assert "claude · Claude weekly all models" in lines[row]
    assert lines[row + 1].startswith("52% left · low 0% · empty in 2.1d · resets Sat")
    assert lines[row + 2].startswith("░")
    assert lines[row + 6].startswith("1h ~24%/day · 6h 16%/day")
    assert not lines[row + 7].strip()


def test_a_wide_burn_column_stacks_instead_of_squeezing_the_chart() -> None:
    window = history_window(CLAUDE_WEEKLY, state="runs_out")
    window["burn"]["rates"][0]["percent_per_day"] = 1e24
    lines = _print(history_view({"claude": [window]}), 80)
    assert _rule(lines) == (0, 80)


def _low(name: str) -> dict[str, Any]:
    return history_window(
        session_periods(1, used=90.0), key=name, label=name, period_kind="session"
    )


def test_low_secondary_windows_share_the_line_under_the_chart() -> None:
    claude = history_window(CLAUDE_WEEKLY, state="runs_out")
    view = history_view(
        {"claude": [claude, *(_low(f"Session {n}") for n in "abcd")]},
        group_by="weekly",
    )
    for width in (102, 60):
        lines = _print(view, width)
        line = next(line for line in lines if "Session a" in line)
        assert "Session a: 10% left · Session b: 10% left" in line
        assert re.search(r" \+[12] more", line)
    assert "+" not in next(line for line in _print(view, 200) if "Session a" in line)
    lines = _print(view, 102)
    row = next(index for index, text in enumerate(lines) if "claude" in text)
    assert "Session a" in lines[row + 4]


def test_a_secondary_name_too_long_for_the_line_keeps_the_count() -> None:
    claude = history_window(CLAUDE_WEEKLY, state="runs_out")
    view = history_view(
        {"claude": [claude, _low("x" * 90), _low("second")]}, group_by="weekly"
    )
    line = next(line for line in _print(view, 80) if "xxx" in line)
    assert "… +1 more" in line


def test_no_history_keeps_the_live_numbers_without_a_chart() -> None:
    view = history_view(
        {
            "claude": [history_window((), state="unknown", resets_in=48.0)],
            "codex": [history_window((), state="unknown", resets_in=48.0)],
        }
    )
    for width in (102, 76, 60):
        lines = _print(view, width)
        text = "\n".join(lines)
        assert text.count("The chart starts with the next reading.") == 1
        assert text.count("75% left") == 2
        assert "resets Thu 20:30" in text
        assert "forecast" not in text
        assert "missing samples" not in text
        assert "┬" not in text


def test_an_empty_past_range_does_not_promise_a_reading() -> None:
    view = history_view({"claude": [history_window((), state=None)]})
    text = "\n".join(_print(view))
    assert "No readings in this range." in text
    assert "next reading" not in text


def test_past_range_page_has_no_now() -> None:
    end_ts = HISTORY_NOW - 2 * DAY
    window = history_window(CODEX_WEEKLY, state=None, now_ts=end_ts)
    lines = _print(history_view({"codex": [window]}, end_ts=end_ts))
    _rule(lines)
    assert not any(re.search(r"\bnow\b", line) for line in lines)


def test_ascii_page_charts_are_ascii() -> None:
    lines = _print(_fleet(), unicode=False, selected="claude")
    first = next(index for index, line in enumerate(lines) if "Allowance" in line)
    last = next(index for index, line in enumerate(lines) if "Tightest Now" in line)
    assert all(line.isascii() for line in lines[first:last])
    text = "\n".join(lines[first:last])
    assert "Trend % left # seen +++ forecast : reset x empty" in text


@pytest.mark.parametrize("width", [60, 102])
def test_every_line_of_a_row_opens_its_provider(width: int) -> None:
    view = _fleet()
    console = _console(width, color=True)
    rendered = console.render_lines(
        render_usage_stats(view, history_context(width), selected_provider="codex"),
        console.options,
    )
    owners: list[str | None] = []
    for line in rendered:
        found = {
            (segment.style.meta if segment.style else {}).get("usage_provider")
            for segment in line
            if segment.text
        }
        # A click anywhere on a line, padding included, means the same thing.
        assert len(found) == 1, line
        owners.append(found.pop())
    rows = 5 if width == 102 else 8
    for name in ("claude", "codex", "agy", "muse", "grok"):
        assert owners.count(name) == rows
    text = ["".join(segment.text for segment in line) for line in rendered]
    assert all(
        owner
        for owner, line in zip(owners, text, strict=True)
        if "█" in line and "seen" not in line
    )


def test_overview_reads_only_the_full_resolution_buckets() -> None:
    view = _fleet()
    before = _print(view)
    for provider in view.providers:
        for window in provider["windows"]:
            del window["bin_variants"]
    assert _print(view) == before


@pytest.mark.parametrize("span", [DAY / 24, DAY, WEEK, 30 * DAY, 90 * DAY])
def test_every_range_prints_a_complete_page(span: float) -> None:
    hours = span / 3_600
    window = history_window(
        (((-hours, 0.0), (0.0, 60.0)),), span=span, resets_in=hours / 2
    )
    for width in (56, 80, 102, 160):
        view = history_view({"claude": [window]}, span=span)
        lines = _print(view, width)
        start, chart_width = _rule(lines)
        printed = [_cells(line, start, chart_width) for line in lines]
        chart = _expected_charts(view, chart_width)[0]
        assert any(printed[i : i + 4] == chart for i in range(len(printed)))
