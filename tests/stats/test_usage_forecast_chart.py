"""Drawing of the allowance chart, its axis, and its legend."""

from __future__ import annotations

import pytest
from rich.cells import cell_len
from rich.text import Text

from sase.integrations.provider_palette import (
    provider_bar_style,
    provider_idle_bar_style,
)
from sase.stats.render.usage_burn import (
    BURN_FORECAST_STYLES,
    burn_forecast_style,
    burn_verdict,
)
from sase.stats.render.usage_charts import (
    usage_axis_lines,
    usage_chart_legend,
    usage_forecast_chart,
    usage_left_style,
)
from sase.stats.render.usage_timeline import (
    UsageColumn,
    UsageColumnKind as Kind,
    UsageTimeAxis,
    UsageTimeline,
)
from tests.stats._usage_history_fixtures import (
    CLAUDE_WEEKLY,
    HISTORY_NOW,
    HOUR,
    NEW_YORK,
    history_context,
    history_window,
)

_FILL = "#123456"
_FORECAST = "#654321"


def _draw(
    *columns: UsageColumn,
    rows: int = 4,
    now_column: int | None = None,
    color: bool = True,
    unicode: bool = True,
) -> list[str]:
    return [
        line.plain
        for line in _lines(
            *columns, rows=rows, now_column=now_column, color=color, unicode=unicode
        )
    ]


def _lines(
    *columns: UsageColumn,
    rows: int = 4,
    now_column: int | None = None,
    color: bool = True,
    unicode: bool = True,
) -> tuple[Text, ...]:
    return usage_forecast_chart(
        UsageTimeline(columns, now_column, 0),
        history_context(color=color, unicode=unicode),
        rows=rows,
        fill_style=_FILL,
        forecast_style=_FORECAST,
    )


def _level(left: float, kind: Kind = Kind.LEVEL) -> UsageColumn:
    return UsageColumn(kind, left)


def test_four_rows_give_thirty_two_heights_and_never_nothing() -> None:
    def height(left: float) -> int:
        cells = [row for row in _draw(_level(left)) if row not in " ▔"]
        return sum("▁▂▃▄▅▆▇█".index(cell) + 1 for cell in cells)

    assert [height(left) for left in (0.01, 1, 3.125, 50, 98, 99, 100)] == [
        1,
        1,
        1,
        16,
        31,
        32,
        32,
    ]
    assert {height(left / 4) for left in range(1, 401)} == set(range(1, 33))


@pytest.mark.parametrize("rows", [1, 4, 10])
@pytest.mark.parametrize("unicode", [True, False])
def test_chart_is_exactly_the_requested_size(rows: int, unicode: bool) -> None:
    columns = [UsageColumn(kind, 40.0) for kind in Kind] * 7
    drawn = _draw(*columns, rows=rows, now_column=3, unicode=unicode)
    assert [cell_len(line) for line in drawn] == [len(columns)] * rows


def test_each_mark() -> None:
    columns = (
        UsageColumn(Kind.EMPTY),
        UsageColumn(Kind.RESET),
        _level(50),
        UsageColumn(Kind.GAP),
        _level(50),
        _level(25, Kind.FORECAST),
        UsageColumn(Kind.BLANK),
        UsageColumn(Kind.BLANK, in_period=False),
    )
    assert _draw(*columns, now_column=4) == [
        "░┊▔▔│▔▔ ",
        "░┊  │   ",
        "░┊█ █   ",
        "░┊█·██  ",
    ]
    assert _draw(*columns, now_column=4, unicode=False) == [
        "x:  |   ",
        "x:  |   ",
        "x:# #   ",
        "x:#.#+  ",
    ]


def test_now_only_fills_blank_cells() -> None:
    assert _draw(_level(100), now_column=0) == ["█"] * 4
    assert _draw(UsageColumn(Kind.EMPTY), now_column=0) == ["░"] * 4
    assert _draw(UsageColumn(Kind.GAP), now_column=0) == ["│", "│", "│", "·"]


def test_forecast_differs_from_the_past_without_color() -> None:
    past, forecast = _level(80), _level(80, Kind.FORECAST)
    assert _draw(past, forecast)[-1] == "██"
    assert _draw(past, forecast, color=False)[-1] == "█▒"
    assert _draw(past, forecast, color=False, unicode=False)[-1] == "#+"


def test_ascii_keeps_a_sliver_visible() -> None:
    assert _draw(_level(0.5), unicode=False) == [" ", " ", " ", "#"]
    assert _draw(_level(100), unicode=False) == ["#"] * 4


def test_colors_are_fixed_and_now_uses_the_default_foreground() -> None:
    line = _lines(_level(20), _level(20, Kind.FORECAST), UsageColumn(Kind.EMPTY))[-1]
    assert [str(span.style) for span in line.spans] == [
        _FILL,
        _FORECAST,
        usage_left_style(0.0),
    ]
    now = _lines(_level(20), now_column=0)[0]
    assert [str(span.style) for span in now.spans] == ["bold"]
    assert all("dim" not in tone for tone in BURN_FORECAST_STYLES)


def test_idle_fill_is_darker_in_the_same_hue() -> None:
    def channels(style: str) -> list[int]:
        return [int(style[index : index + 2], 16) for index in (1, 3, 5)]

    for provider in ("claude", "codex", "grok", "agy", "muse", None):
        normal = channels(provider_bar_style(provider))
        idle = channels(provider_idle_bar_style(provider))
        assert idle == [int(value * 0.6) for value in normal]


def test_forecast_tone_always_follows_the_verdict() -> None:
    tones: dict[str, str] = {}
    for state in ("lasts", "runs_out", "used_up", "idle", "unknown"):
        for ratio in (None, 0.5, 1.2, 9.0):
            window = history_window(CLAUDE_WEEKLY, state=state)
            for rate in window["burn"]["rates"]:
                rate["budget_ratio"] = ratio
            verdict = str(burn_verdict(window, now_ts=HISTORY_NOW).style)
            tone = burn_forecast_style(window, now_ts=HISTORY_NOW)
            assert tones.setdefault(verdict, tone) == tone
    # Green, amber, and red each have their own tone.
    assert set(BURN_FORECAST_STYLES) <= set(tones.values())


def test_axis_lines_mark_every_label() -> None:
    axis = UsageTimeAxis(HISTORY_NOW, HOUR / 2, 48, 0, True, NEW_YORK)
    labels, rule = usage_axis_lines(axis, history_context())
    assert labels.plain == "    Tue 22       06:00       12:00           now"
    assert len(rule.plain) == 48
    assert [index for index, mark in enumerate(rule.plain) if mark == "┬"] == [
        7,
        19,
        31,
        47,
    ]
    assert [str(span.style) for span in labels.spans][-1] == "bold"
    ascii_lines = usage_axis_lines(axis, history_context(unicode=False))
    assert all(line.plain.isascii() for line in ascii_lines)


def test_legend_leaves_room_for_the_trend_heading_in_48_columns() -> None:
    for unicode in (True, False):
        for color in (True, False):
            legend = usage_chart_legend(
                history_context(color=color, unicode=unicode),
                forecast_styles=BURN_FORECAST_STYLES,
            )
            assert cell_len(f"Trend {legend.plain}") == 48
    assert legend.plain == "% left # seen +++ forecast : reset x empty"


def test_legend_swatches_keep_the_colors_of_the_chart() -> None:
    legend = usage_chart_legend(history_context(), forecast_styles=BURN_FORECAST_STYLES)
    # A dim base style would fade every swatch along with the words.
    assert not legend.style
    swatches = {
        str(span.style)
        for span in legend.spans
        if not legend.plain[span.start : span.end].strip("█░")
    }
    assert swatches == {*BURN_FORECAST_STYLES, usage_left_style(0.0)}
