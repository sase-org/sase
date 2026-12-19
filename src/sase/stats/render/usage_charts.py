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
