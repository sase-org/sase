"""The Drilldown's large allowance chart, which answers "will it last?".

The columns are the Overview's. Only this chart has room to name its marks where
they stand, to show the pace that would just last to the reset, and to add a strip
that shows when the allowance was burned.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from rich.panel import Panel
from rich.text import Text

from sase.stats.render.context import RenderContext
from sase.stats.render.usage_burn import (
    burn_forecast_style,
    clock_text,
    usage_query_ts,
)
from sase.stats.render.usage_charts import (
    UsageCell,
    usage_axis_lines,
    usage_bar_strip,
    usage_cell_lines,
    usage_chart_cells,
    usage_fill_style,
    usage_left_style,
    usage_left_text,
    usage_no_chart_note,
)
from sase.stats.render.usage_timeline import (
    UsageTimeAxis,
    usage_axis,
    usage_column_burn,
    usage_safe_pace,
    usage_timeline,
)
from sase.stats.usage.models import UsageStatsView

_ROWS = 10
_BURN_ROWS = 3
_GUTTER = len("100% ")
# Two border cells and one cell of padding on each side.
_FRAME = 4
_LABEL_GAP = 3
# How far "empty" starts before the hatching, so that it straddles the edge.
_EMPTY_LEAD = 3
# The heights one row gives a thin line, lowest first.
_THIN_LINES = "▁─▔"
# Keeps float noise from pushing a scale to its next step.
_EPSILON = 1e-6


def usage_drilldown_chart(
    view: UsageStatsView,
    window: Mapping[str, Any],
    ctx: RenderContext,
    *,
    provider_id: str,
) -> Panel:
    """Return the focused window's chart with its gutter, labels, and axis."""
    title = f"{window.get('label') or window.get('key')} · % left"
    now_ts = usage_query_ts(view, ctx)
    query_range = view.query.range
    axis = usage_axis(
        [window],
        range_start_ts=query_range.start_ts,
        range_end_ts=query_range.end_ts,
        now_ts=now_ts,
        all_time=query_range.start_ts <= 0,
        width=max(1, ctx.width - _FRAME - _GUTTER),
        timezone=ctx.timezone,
    )
    if axis is None:
        note = usage_no_chart_note(live=_outlook(window) is not None)
        return Panel(note, title=title, border_style="dim", padding=(0, 1))

    timeline = usage_timeline(window, axis)
    # Notes go below the chart, since a long window name can fill the title.
    notes: list[str] = []
    if timeline.hidden_resets:
        notes.append(f"{timeline.hidden_resets} resets not drawn")
    fill_style = usage_fill_style(window, provider_id)
    cells = usage_chart_cells(
        timeline,
        ctx,
        rows=_ROWS,
        fill_style=fill_style,
        forecast_style=burn_forecast_style(window, now_ts=now_ts),
    )
    pace = _pace_cells(cells, usage_safe_pace(window, axis), ctx)
    _place_labels(cells, _labels(window, axis), avoid=pace.keys())
    # A label that had nowhere else to go may have taken a cell of the line.
    pace = {spot: cell for spot, cell in pace.items() if cells[spot[0]][spot[1]].blank}
    for (row, column), cell in pace.items():
        cells[row][column] = cell
    if pace:
        notes.append(f"{_thin_line(ctx)} safe pace")

    axis_labels, axis_rule = usage_axis_lines(axis, ctx)
    lines = [
        *zip(_left_marks(), usage_cell_lines(cells), strict=True),
        *_burn_lines(window, axis, ctx, style=fill_style),
        ("", axis_rule),
        ("", axis_labels),
    ]
    body = Text("\n", no_wrap=True).join(
        # Only the gutter is dim; as a base style it would fade the chart too.
        Text.assemble((f"{mark:>{_GUTTER - 1}} ", "dim"), line)
        for mark, line in lines
    )
    return Panel(
        body,
        title=title,
        subtitle=" · ".join(notes) or None,
        border_style="dim",
        padding=(0, 1),
    )


def _left_marks() -> list[str]:
    """Label the row whose top edge is 100% or 50%, and the row on the floor."""
    marks = [""] * _ROWS
    marks[0], marks[_ROWS // 2], marks[-1] = "100%", "50%", "0%"
    return marks


# --- burn strip --------------------------------------------------------------


def _burn_lines(
    window: Mapping[str, Any], axis: UsageTimeAxis, ctx: RenderContext, *, style: str
) -> list[tuple[str, Text]]:
    """Return the strip with its gutter marks, or nothing when nothing burned."""
    burned = usage_column_burn(window, axis)
    if not burned:
        return []
    ceiling, top = _burn_scale(max(burned))
    future = (0.0,) * axis.future_columns
    strip = usage_bar_strip(
        (*burned, *future), ctx, ceiling=ceiling, rows=_BURN_ROWS, style=style
    )
    caption = f"{'burned per column':<{axis.width}}"[: axis.width]
    return [
        ("", Text(" " * axis.width)),
        *zip((top, *[""] * (_BURN_ROWS - 2), "0%"), strip, strict=True),
        ("", Text(caption, style="dim")),
    ]


def _burn_scale(peak: float) -> tuple[float, str]:
    """Return the strip's upper end, just above *peak*, and a label for the gutter.

    A column that spans many short periods can burn far more than one allowance.
    """
    if peak > 999:
        thousands = math.ceil(peak / 1_000)
        return thousands * 1_000.0, f"{thousands}k%"
    if peak > 9.9:
        ceiling = float(math.ceil(peak - _EPSILON))
    else:
        ceiling = max(1, math.ceil(peak * 10 - _EPSILON)) / 10
    return ceiling, f"{ceiling:g}%"


# --- safe pace ---------------------------------------------------------------


def _pace_cells(
    cells: Sequence[Sequence[UsageCell]], pace: Mapping[int, float], ctx: RenderContext
) -> dict[tuple[int, int], UsageCell]:
    """Return the thin pace line, limited to cells that are still blank."""
    drawn: dict[tuple[int, int], UsageCell] = {}
    rows = len(cells)
    for column, left in pace.items():
        height = left / 100.0 * rows
        from_floor = min(rows - 1, math.floor(height))
        row = rows - 1 - from_floor
        if not cells[row][column].blank:
            continue
        third = min(len(_THIN_LINES) - 1, int((height - from_floor) * len(_THIN_LINES)))
        glyph = _THIN_LINES[third] if ctx.unicode else _thin_line(ctx)
        drawn[row, column] = UsageCell(glyph)
    return drawn


def _thin_line(ctx: RenderContext) -> str:
    return "─" if ctx.unicode else "-"


# --- labels ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Label:
    """A note beside a mark, with the places it may stand, best first."""

    text: str
    style: str
    rows: Sequence[int]
    offsets: Sequence[int]


def _labels(window: Mapping[str, Any], axis: UsageTimeAxis) -> list[_Label]:
    """Name now, the forecast's end, and the next reset, most important first."""
    labels: list[_Label] = []
    top_down = range(_ROWS)
    current = _mapping(window.get("current"))
    used = _number(current.get("used_percent"))
    if (
        axis.now_column is not None
        and used is not None
        and not current.get("reset_passed")
    ):
        text = f"now {usage_left_text(used)}"
        labels.append(_Label(text, "bold", top_down, _beside(axis.now_column, text)))

    outlook = _mapping(_outlook(window))
    empty_ts = _charted_future(outlook.get("projected_exhaustion_ts"), axis)
    if outlook.get("state") == "runs_out" and empty_ts is not None:
        text = f"empty {_clock(empty_ts, axis)}"
        column = axis.column_of(empty_ts)
        middle = _ROWS // 2 - 1
        labels.append(
            _Label(
                text,
                f"bold {usage_left_style(0.0)}",
                sorted(top_down, key=lambda row: abs(row - middle)),
                sorted(
                    range(column - len(text), column + 1),
                    key=lambda offset: abs(offset - (column - _EMPTY_LEAD)),
                ),
            )
        )

    reset_ts = _charted_future(outlook.get("reset_ts"), axis)
    if reset_ts is not None:
        text = f"reset {_clock(reset_ts, axis)}"
        # The line usually ends the chart, so its label belongs before it.
        offsets = _beside(axis.column_of(reset_ts), text)[::-1]
        labels.append(_Label(text, "", top_down, offsets))
    return labels


def _beside(column: int, text: str) -> list[int]:
    """Return the offsets one cell to the right and to the left of a line."""
    return [column + 2, column - 1 - len(text)]


def _place_labels(
    cells: list[list[UsageCell]],
    labels: Iterable[_Label],
    *,
    avoid: Iterable[tuple[int, int]],
) -> None:
    """Write each label where it hides nothing, dropping one that never fits."""
    taken: set[tuple[int, int]] = set()
    pace = set(avoid)
    for label in labels:
        spot = _spot(cells, label, taken | pace) or _spot(cells, label, taken)
        if spot is None:
            continue
        row, start = spot
        end = start + len(label.text)
        for column, glyph in enumerate(label.text, start):
            cells[row][column] = UsageCell(glyph, label.style)
        # Hatching or a ceiling that touches the text would make it hard to read.
        for column in (start - 1, end):
            if 0 <= column < len(cells[row]) and _is_open(cells[row][column]):
                cells[row][column] = UsageCell(" ")
        taken.update(
            (row, column) for column in range(start - _LABEL_GAP, end + _LABEL_GAP)
        )


def _spot(
    cells: Sequence[Sequence[UsageCell]], label: _Label, taken: set[tuple[int, int]]
) -> tuple[int, int] | None:
    """Return the first row and offset where only blanks or hatching are covered."""
    for row in label.rows:
        for start in label.offsets:
            end = start + len(label.text)
            if start < 0 or end > len(cells[row]):
                continue
            if all(
                _is_open(cell) and (row, column) not in taken
                for column, cell in enumerate(cells[row][start:end], start)
            ):
                return row, start
    return None


def _is_open(cell: UsageCell) -> bool:
    """Return whether a label may cover *cell* without hiding a level or a line."""
    return cell.blank or cell.hatched


def _clock(ts: float, axis: UsageTimeAxis) -> str:
    return clock_text(ts, now_ts=axis.now_ts, timezone=axis.timezone)


def _charted_future(value: object, axis: UsageTimeAxis) -> float | None:
    """Return an instant only when it lies after now and still on the axis."""
    ts = _number(value)
    if ts is None or ts <= axis.now_ts or axis.column_of(ts) >= axis.width:
        return None
    return ts


def _outlook(window: Mapping[str, Any]) -> object:
    """Return the core's outlook, which a range that ended in the past lacks."""
    return _mapping(window.get("burn")).get("outlook")


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


__all__ = ["usage_drilldown_chart"]
