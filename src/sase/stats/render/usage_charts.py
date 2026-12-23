"""FiraCode-safe allowance history charts shared by Usage renderers."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from itertools import groupby
from typing import Any

from rich.text import Text

from sase.ace.tui.widgets._usage_indicator_palette import usage_percent_color
from sase.integrations.provider_palette import provider_bar_style
from sase.stats.render.context import RenderContext
from sase.stats.render.usage_timeline import (
    UsageColumn,
    UsageColumnKind,
    UsageTimeAxis,
    UsageTimeline,
    usage_axis_ticks,
)

_SPARK = "▁▂▃▄▅▆▇█"
_ASCII_SPARK = "_.:-=+*#"


def _usage_chart_variant(ctx: RenderContext) -> str:
    """Choose Rust's pre-binned variant from the available terminal width."""
    if ctx.width >= 120:
        return "120"
    if ctx.width >= 80:
        return "60"
    if ctx.width >= 60:
        return "30"
    return "15"


_VARIANT_ORDER: tuple[str, ...] = ("120", "60", "30", "15")


def _unwrap_variant_bins(selected: object) -> list[dict[str, Any]] | None:
    """Unwrap one pre-binned variant payload into its bin list."""
    if isinstance(selected, Mapping):
        inner = selected.get("bins")
        if isinstance(inner, list):
            return [dict(item) for item in inner if isinstance(item, Mapping)]
        return None
    if isinstance(selected, list):
        return [dict(item) for item in selected if isinstance(item, Mapping)]
    return None


def _variant_bins(window: Mapping[str, Any], variant: str) -> list[dict[str, Any]]:
    """Return the unwrapped bin list for one variant, or [] when absent."""
    variants = window.get("bin_variants")
    if isinstance(variants, Mapping):
        unwrapped = _unwrap_variant_bins(variants.get(variant))
        if unwrapped is not None:
            return unwrapped
    return []


def _choose_variant(
    window: Mapping[str, Any],
    target_width: int,
    explicit: str | None = None,
) -> str:
    """Pick the widest pre-binned variant whose bins fit in *target_width*."""
    if explicit is not None:
        return explicit
    try:
        budget = max(1, int(target_width))
    except Exception:
        return _usage_chart_variant_fallback()
    for variant in _VARIANT_ORDER:
        bins = _variant_bins(window, variant)
        if bins and len(bins) <= budget:
            return variant
    # Fall back to the coarsest variant so the latest buckets still render.
    return "15"


def _usage_chart_variant_fallback() -> str:
    return "15"


def _bins(window: Mapping[str, Any], variant: str) -> list[dict[str, Any]]:
    variants = window.get("bin_variants")
    if isinstance(variants, Mapping):
        unwrapped = _unwrap_variant_bins(variants.get(variant))
        if unwrapped is not None:
            return unwrapped
    fallback = window.get("bins")
    if isinstance(fallback, Mapping):
        inner = _unwrap_variant_bins(fallback)
        if inner is not None:
            return inner
    if isinstance(fallback, list):
        return [dict(item) for item in fallback if isinstance(item, Mapping)]
    return []


def usage_sparkline(
    window: Mapping[str, Any],
    ctx: RenderContext,
    *,
    variant: str | None = None,
    max_width: int | None = None,
    provider: str | None = None,
    critical_percent: float | None = None,
) -> Text:
    """Render peak percent used as a compact, null-aware trend strip."""
    target = max_width if max_width is not None else ctx.width
    chosen = _choose_variant(window, target, explicit=variant)
    # When the window carries no pre-binned variants, fall back to width tiers.
    if not _variant_bins(window, chosen) and variant is None:
        chosen = _usage_chart_variant(ctx)
    bins = _bins(window, chosen)
    ramp = _SPARK if ctx.unicode else _ASCII_SPARK
    text = Text()
    color = provider_bar_style(provider)
    _critical_override = _number(critical_percent)
    critical: float = (
        _critical_override
        if _critical_override is not None
        else (_number(window.get("critical_percent")) or 90.0)
    )
    for bucket in bins:
        value = _number(bucket.get("peak_used_percent"))
        if value is None:
            text.append("·" if ctx.unicode else ".", style="dim")
            continue
        level = max(
            0, min(len(ramp) - 1, math.ceil(max(0.0, min(value, 100.0)) / 100 * 7))
        )
        glyph = ramp[level]
        if value >= critical:
            text.append(glyph, style="bold #FF5F5F")
        else:
            text.append(glyph, style=color)
    return text


def usage_band_chart(
    window: Mapping[str, Any],
    ctx: RenderContext,
    *,
    provider: str | None = None,
    rows: int = 3,
    selected: bool = False,
    variant: str | None = None,
    max_width: int | None = None,
    warn_percent: float | None = None,
    critical_percent: float | None = None,
) -> Text:
    """Render a null-aware vertical band chart using peak percent used.

    Each column keeps its pre-binned time interval. A solid column shows peak
    used capacity, reset incidents mark the time axis, and missing intervals
    remain visibly empty instead of becoming zero-percent readings.
    """
    target = max_width if max_width is not None else ctx.width
    chosen = _choose_variant(window, target, explicit=variant)
    if not _variant_bins(window, chosen) and variant is None:
        chosen = _usage_chart_variant(ctx)
    bins = _bins(window, chosen)
    if not bins:
        return Text("—" if ctx.unicode else "-", style="dim")
    width = max(1, len(bins))
    rows = max(1, rows)
    chart_rows: list[list[tuple[str, str]]] = [
        [(" ", "") for _ in range(width)] for _ in range(rows)
    ]
    _critical_override = _number(critical_percent)
    critical: float = (
        _critical_override
        if _critical_override is not None
        else (_number(window.get("critical_percent")) or 90.0)
    )
    _warn_override = _number(warn_percent)
    warn: float = (
        _warn_override
        if _warn_override is not None
        else (_number(window.get("warn_percent")) or 75.0)
    )
    style = provider_bar_style(provider)
    for column, bucket in enumerate(bins):
        value = _number(bucket.get("peak_used_percent"))
        if value is None:
            chart_rows[-1][column] = (("·" if ctx.unicode else "."), "dim")
            continue
        clamped = max(0.0, min(value, 100.0))
        height = min(rows, max(0, math.ceil(clamped / 100 * rows)))
        fill_style = "bold #FF5F5F" if value >= critical else style
        for row in range(rows - height, rows):
            chart_rows[row][column] = ("█" if ctx.unicode else "#", fill_style)
        if bucket.get("reset_count") or bucket.get("exhausted"):
            mark = "│" if ctx.unicode else "|"
            chart_rows[-1][column] = (mark, "bold #FF5F5F")

    prefix = "  " if selected else ""
    text = Text()
    if selected:
        text.append("▸ " if ctx.unicode else "> ", style="bold")
    for row_index, cells in enumerate(chart_rows):
        if row_index:
            text.append("\n" + prefix)
        for column, (glyph, cell_style) in enumerate(cells):
            bucket = bins[column]
            value = _number(bucket.get("peak_used_percent"))
            warn_row = rows - max(1, math.ceil(warn / 100 * rows))
            critical_row = rows - max(1, math.ceil(critical / 100 * rows))
            if glyph == " " and row_index in {warn_row, critical_row}:
                glyph = "┄" if ctx.unicode else "-"
                cell_style = "dim" if row_index == warn_row else "bold #FF5F5F"
            text.append(glyph, style=cell_style)
    if bins:
        text.append("\n" + prefix)
        if ctx.unicode:
            tick_row = "".join(
                "╵" if (bucket.get("reset_count") or bucket.get("exhausted")) else " "
                for bucket in bins
            )
            text.append(tick_row, style="dim")
            text.append("\n" + prefix + "└", style="dim")
            for bucket in bins[1:]:
                if bucket.get("reset_count") or bucket.get("exhausted"):
                    text.append("┴", style="bold #FF5F5F")
                else:
                    text.append("─", style="dim")
        else:
            tick_row = "".join(
                "^" if (bucket.get("reset_count") or bucket.get("exhausted")) else " "
                for bucket in bins
            )
            text.append(tick_row, style="dim")
            text.append("\n" + prefix + "+", style="dim")
            for bucket in bins[1:]:
                if bucket.get("reset_count") or bucket.get("exhausted"):
                    text.append("+", style="bold #FF5F5F")
                else:
                    text.append("-", style="dim")
    return text


def usage_axis_lines(axis: UsageTimeAxis, ctx: RenderContext) -> tuple[Text, Text]:
    """Return the label line and the ruled tick line, both ``axis.width`` wide."""
    labels = Text(no_wrap=True)
    rule = ["─" if ctx.unicode else "-"] * axis.width
    for tick in usage_axis_ticks(axis):
        labels.append(" " * (tick.offset - len(labels)))
        labels.append(tick.label, style="bold" if tick.is_now else "dim")
        rule[tick.column] = "┬" if ctx.unicode else "+"
    labels.append(" " * (axis.width - len(labels)))
    return labels, Text("".join(rule), style="dim", no_wrap=True)


def usage_forecast_chart(
    timeline: UsageTimeline,
    ctx: RenderContext,
    *,
    rows: int,
    fill_style: str,
    forecast_style: str,
) -> tuple[Text, ...]:
    """Draw what was left, "now", and the forecast to the next reset.

    The result is always exactly *rows* lines of one cell per timeline column,
    so a caller that sizes the axis to its cell never has to crop.
    """
    styles = {
        UsageColumnKind.LEVEL: fill_style,
        UsageColumnKind.FORECAST: forecast_style,
        UsageColumnKind.EMPTY: usage_left_style(0.0),
    }
    cells = [
        _column_cells(
            column,
            ctx,
            rows=rows,
            style=styles.get(column.kind, ""),
            is_now=index == timeline.now_column,
        )
        for index, column in enumerate(timeline.columns)
    ]
    return tuple(_joined_cells(row) for row in zip(*cells, strict=True))


def usage_chart_legend(ctx: RenderContext, *, forecast_styles: tuple[str, ...]) -> Text:
    """Name the four marks a chart is read by, one swatch per forecast tone."""
    marks = _marks(ctx)
    # Only the words are dim: a swatch has to match the color it stands for.
    legend = Text(no_wrap=True)
    legend.append("% left ", style="dim")
    legend.append(marks.fill)
    legend.append(" seen ", style="dim")
    for style in forecast_styles:
        legend.append(marks.forecast, style=style)
    legend.append(" forecast ", style="dim")
    legend.append(marks.reset)
    legend.append(" reset ", style="dim")
    legend.append(marks.empty, style=usage_left_style(0.0))
    legend.append(" empty", style="dim")
    return legend


@dataclass(frozen=True, slots=True)
class _Marks:
    """The glyph for each chart mark in one character set."""

    fill: str
    forecast: str
    empty: str
    reset: str
    now: str
    gap: str
    cap: str


def _marks(ctx: RenderContext) -> _Marks:
    if not ctx.unicode:
        return _Marks("#", "+", "x", ":", "|", ".", " ")
    # Without color, only the glyph can tell a forecast from the past.
    return _Marks("█", "█" if ctx.color else "▒", "░", "┊", "│", "·", "▔")


def _column_cells(
    column: UsageColumn,
    ctx: RenderContext,
    *,
    rows: int,
    style: str,
    is_now: bool,
) -> list[tuple[str, str]]:
    """Return one column's glyph and style for each row, top first."""
    marks = _marks(ctx)
    if column.kind is UsageColumnKind.EMPTY:
        return [(marks.empty, style)] * rows
    if column.kind is UsageColumnKind.RESET:
        return [(marks.reset, "")] * rows
    blank = (marks.now, "bold") if is_now else (" ", "")
    cells = [blank] * rows
    if column.in_period and not is_now:
        cells[0] = (marks.cap, "dim")
    if column.kind is UsageColumnKind.GAP:
        cells[-1] = (marks.gap, "dim")
    elif column.kind in (UsageColumnKind.LEVEL, UsageColumnKind.FORECAST):
        full = marks.fill if column.kind is UsageColumnKind.LEVEL else marks.forecast
        for from_floor, glyph in enumerate(_bar(column.left, full, ctx, rows=rows)):
            cells[rows - 1 - from_floor] = (glyph, style)
    return cells


def _bar(left: float, full: str, ctx: RenderContext, *, rows: int) -> str:
    """Return the filled cells of one bar, floor first, never quite empty."""
    steps = len(_SPARK)
    level = math.floor(left / 100.0 * rows * steps + 0.5)
    level = max(1, min(rows * steps, level))
    if not ctx.unicode:
        return full * max(1, (level + steps // 2) // steps)
    whole, part = divmod(level, steps)
    return full * whole + (_SPARK[part - 1] if part else "")


def _joined_cells(cells: Iterable[tuple[str, str]]) -> Text:
    """Join cells into one line, with one span per run of equal style."""
    line = Text(no_wrap=True)
    for style, run in groupby(cells, key=lambda cell: cell[1]):
        line.append("".join(glyph for glyph, _ in run), style=style)
    return line


def usage_left_text(used_percent: object) -> str:
    """Format remaining capacity using the Rust policy, preserving <1% and 0%."""
    used = _number(used_percent)
    if used is None:
        return "—"
    try:
        from sase.llm_provider.usage.store import provider_usage_format_remaining_text

        return provider_usage_format_remaining_text(used)
    except Exception:
        remaining = max(0.0, min(100.0, 100.0 - used))
        if remaining == 0:
            return "0%"
        if remaining < 1:
            return "<1%"
        return f"{remaining:.0f}%"


def usage_left_style(remaining: object) -> str:
    """Use the shared usage indicator palette for remaining-value emphasis."""
    value = _number(remaining)
    if value is None:
        return "dim"
    return usage_percent_color(value, dark=True)


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


__all__ = [
    "usage_axis_lines",
    "usage_band_chart",
    "usage_chart_legend",
    "usage_forecast_chart",
    "usage_left_style",
    "usage_left_text",
    "usage_sparkline",
]
