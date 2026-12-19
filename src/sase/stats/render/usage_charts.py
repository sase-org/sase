"""FiraCode-safe allowance history charts shared by Usage renderers."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from rich.text import Text

from sase.ace.tui.widgets._usage_indicator_palette import usage_percent_color
from sase.integrations.provider_palette import provider_bar_style
from sase.stats.render.context import RenderContext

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


def _bins(window: Mapping[str, Any], variant: str) -> list[dict[str, Any]]:
    variants = window.get("bin_variants")
    selected = variants.get(variant) if isinstance(variants, Mapping) else None
    if not isinstance(selected, list):
        selected = window.get("bins")
    return (
        [dict(item) for item in selected if isinstance(item, Mapping)]
        if isinstance(selected, list)
        else []
    )


def usage_sparkline(
    window: Mapping[str, Any],
    ctx: RenderContext,
    *,
    variant: str | None = None,
    provider: str | None = None,
) -> Text:
    """Render peak percent used as a compact, null-aware trend strip."""
    bins = _bins(window, variant or _usage_chart_variant(ctx))
    ramp = _SPARK if ctx.unicode else _ASCII_SPARK
    text = Text()
    color = provider_bar_style(provider)
    critical = _number(window.get("critical_percent")) or 90.0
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
) -> Text:
    """Render a null-aware vertical band chart using peak percent used.

    Each column keeps its pre-binned time interval. A solid column shows peak
    used capacity, reset incidents mark the time axis, and missing intervals
    remain visibly empty instead of becoming zero-percent readings.
    """
    variant = _usage_chart_variant(ctx)
    bins = _bins(window, variant)
    width = max(1, len(bins))
    rows = max(1, rows)
    chart_rows: list[list[tuple[str, str]]] = [
        [(" ", "") for _ in range(width)] for _ in range(rows)
    ]
    critical = _number(window.get("critical_percent")) or 90.0
    warn = _number(window.get("warn_percent")) or 75.0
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

    text = Text()
    if selected:
        text.append("▸ " if ctx.unicode else "> ", style="bold")
    for row_index, cells in enumerate(chart_rows):
        if row_index:
            text.append("\n  " if selected else "\n  ")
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
        text.append("\n  " if selected else "\n  ")
        if ctx.unicode:
            text.append("╵" * width, style="dim")
            text.append("\n  └" + "─" * max(0, width - 1), style="dim")
        else:
            text.append("^" * width, style="dim")
            text.append("\n  +" + "-" * max(0, width - 1), style="dim")
    return text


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
    "usage_band_chart",
    "usage_left_style",
    "usage_left_text",
    "usage_sparkline",
]
