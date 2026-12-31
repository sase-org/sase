"""Wording for allowance burn: rates, verdicts, and projections.

``sase-core`` measures burn and decides the outlook. This module is the only
place that turns its ``burn`` wire into text and color, so the Overview, the
Drilldown, and the Markdown report always agree. Color only reinforces the
text; plain and ASCII output carry the same information.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from datetime import datetime, tzinfo
from typing import Any

from rich.text import Text

from sase.stats.render.context import RenderContext
from sase.stats.render.usage_charts import usage_left_style, usage_left_text
from sase.stats.usage.models import UsageStatsView

_HOUR = 3_600.0
_DAY = 86_400.0
_WEEK = 7 * _DAY
# "ends ~18% left", the widest usual verdict, sets the width every cell shares.
_CELL_WIDTH = 14
_AMBER_RATIO = 1.5
_RATIO_EPSILON = 1e-9

_GREEN = usage_left_style(65.0)
_AMBER = usage_left_style(35.0)
_RED = usage_left_style(0.0)
_DIM = "dim"
# Darker tones of the verdict colors, so a forecast never looks like history.
_FORECAST_TONES = {_GREEN: "#508660", _AMBER: "#8F783E", _RED: "#9A4247"}
# A run-out without a known reset has no budget to judge it by.
_FORECAST_NEUTRAL = "#77778A"

BURN_FORECAST_STYLES: tuple[str, ...] = tuple(_FORECAST_TONES.values())


def usage_query_ts(view: UsageStatsView, ctx: RenderContext) -> float:
    """Return the clock the core projected from, not the time of this render."""
    try:
        return datetime.fromisoformat(view.generated_at).timestamp()
    except ValueError:
        return ctx.now.timestamp()


def burned_text(value: object) -> str:
    """Format burn as a share of one allowance; resets push it past 100%."""
    burned = _number(value) or 0.0
    if burned <= 0:
        return "0%"
    if burned < 1:
        return "<1%"
    return f"{burned:,.0f}%"


def burn_cell(
    window: Mapping[str, Any],
    *,
    now_ts: float,
    fallback: str,
    unicode: bool = True,
) -> Text:
    """Return the Overview cell: the verdict, then one aligned rate per period.

    *fallback* names the data source when there is too little history for rates.
    """
    burn = _mapping(window.get("burn"))
    if not burn:
        return Text(_unknown(unicode), style=_DIM)
    rates = _rates(burn)
    lines: list[Text] = []
    if burn.get("outlook") is not None:
        verdict = _verdict(burn, now_ts=now_ts, unicode=unicode)
        if rates or verdict.plain != _unknown(unicode):
            lines.append(verdict)
    if not rates:
        lines.append(Text(fallback))
        return Text("\n").join(lines)
    labels = [_period_label(rate.get("period_seconds")) for rate in rates]
    values = [_rate_text(rate, unicode=unicode) for rate in rates]
    label_width = max(len(label) for label in labels)
    value_width = max(_CELL_WIDTH - label_width - 1, *(len(value) for value in values))
    for rate, label, value in zip(rates, labels, values, strict=True):
        line = Text(f"{label:<{label_width}} ")
        line.append(f"{value:>{value_width}}", style=_rate_style(rate))
        lines.append(line)
    return Text("\n").join(lines)


def burn_rates_line(window: Mapping[str, Any], *, unicode: bool = True) -> Text:
    """Return every period's rate on one line."""
    rates = _rates(_mapping(window.get("burn")))
    if not rates:
        return Text(_unknown(unicode), style=_DIM)
    parts: list[Text] = []
    for rate in rates:
        part = Text(f"{_period_label(rate.get('period_seconds'))} ")
        part.append(_rate_text(rate, unicode=unicode), style=_rate_style(rate))
        parts.append(part)
    return Text(" · " if unicode else " | ").join(parts)


def burn_verdict(
    window: Mapping[str, Any], *, now_ts: float, unicode: bool = True
) -> Text:
    """Return the short colored verdict, or the unknown marker without one."""
    burn = _mapping(window.get("burn"))
    return _verdict(burn, now_ts=now_ts, unicode=unicode)


def burn_verdict_text(
    window: Mapping[str, Any], *, now_ts: float, unicode: bool = True
) -> str:
    """Return the short verdict as plain text."""
    return burn_verdict(window, now_ts=now_ts, unicode=unicode).plain


def burn_forecast_style(window: Mapping[str, Any], *, now_ts: float) -> str:
    """Return the fill for a forecast: a darker tone of the verdict's own color."""
    verdict = burn_verdict(window, now_ts=now_ts)
    return _FORECAST_TONES.get(str(verdict.style), _FORECAST_NEUTRAL)


def burn_detail_lines(
    window: Mapping[str, Any],
    *,
    now_ts: float,
    format_ts: Callable[[object], str],
    unicode: bool = True,
) -> list[Text]:
    """Return the Drilldown's rates, outlook, and sustainable-rate lines.

    A range that ended in the past has no outlook, so it reports rates alone.
    """
    burn = _mapping(window.get("burn"))
    lines = [Text("Burn rate: ").append_text(burn_rates_line(window, unicode=unicode))]
    if burn.get("outlook") is None:
        return lines
    outlook = _mapping(burn.get("outlook"))
    sentence = _outlook_sentence(burn, now_ts=now_ts, format_ts=format_ts)
    lines.append(Text(f"Outlook: {sentence or _unknown(unicode)}"))
    sustainable = _number(burn.get("sustainable_percent_per_day"))
    if sustainable and outlook.get("state") != "used_up":
        limit = _safe_limit_text(sustainable)
        lines.append(Text(f"Sustainable: up to {limit}/day lasts until the reset"))
    return lines


def _verdict(burn: Mapping[str, Any], *, now_ts: float, unicode: bool) -> Text:
    outlook = _mapping(burn.get("outlook"))
    state = outlook.get("state")
    if state == "used_up":
        return Text("used up", style=_RED)
    idle = _number(outlook.get("idle_seconds"))
    if state == "idle" and idle is not None:
        return Text(f"idle {_period_label(idle)}", style=_DIM)
    empty_ts = _number(outlook.get("projected_exhaustion_ts"))
    if state == "runs_out" and empty_ts is not None:
        style = _rate_style(_basis_rate(burn))
        return Text(f"empty in {time_left_text(empty_ts - now_ts)}", style=style)
    if state == "lasts":
        balance = _projected_balance_text(burn)
        if balance is not None:
            return Text(f"ends {balance}", style=_GREEN)
    return Text(_unknown(unicode), style=_DIM)


def _projected_balance_text(burn: Mapping[str, Any]) -> str | None:
    used_at_reset = _number(
        _mapping(burn.get("outlook")).get("projected_used_at_reset")
    )
    if used_at_reset is None:
        return None
    balance = usage_left_text(used_at_reset)
    return f"~{balance}" if _basis_rate(burn).get("coarse") else balance


def _outlook_sentence(
    burn: Mapping[str, Any],
    *,
    now_ts: float,
    format_ts: Callable[[object], str],
) -> str | None:
    outlook = _mapping(burn.get("outlook"))
    state = outlook.get("state")
    reset_ts = _number(outlook.get("reset_ts"))
    if state == "used_up":
        if reset_ts is None:
            return "used up"
        return f"used up; resets {format_ts(reset_ts)}"

    projection: str | None = None
    empty_ts = _number(outlook.get("projected_exhaustion_ts"))
    if empty_ts is not None:
        projection = (
            f"empty in {time_left_text(empty_ts - now_ts)} ({format_ts(empty_ts)})"
        )
        if reset_ts is not None:
            projection += f", before the reset ({format_ts(reset_ts)})"
    elif reset_ts is not None:
        balance = _projected_balance_text(burn)
        if balance is not None:
            projection = f"{balance} at the reset ({format_ts(reset_ts)})"

    basis = _basis_rate(burn)
    basis_label = _period_label(outlook.get("basis_period_seconds"))
    idle = _number(outlook.get("idle_seconds"))
    if state == "idle" and idle is not None:
        sentence = f"idle for {_period_label(idle)}"
        if projection and (_number(basis.get("percent_per_day")) or 0.0) > 0:
            sentence += f"; if the {basis_label} rate resumes, {projection}"
        return sentence
    if state in {"runs_out", "lasts"} and projection:
        return f"at the {basis_label} rate, {projection}"
    return None


def _basis_rate(burn: Mapping[str, Any]) -> Mapping[str, Any]:
    basis = _mapping(burn.get("outlook")).get("basis_period_seconds")
    for rate in _rates(burn):
        if basis is not None and rate.get("period_seconds") == basis:
            return rate
    return {}


def _rate_text(rate: Mapping[str, Any], *, unicode: bool) -> str:
    value = _number(rate.get("percent_per_day"))
    if value is None:
        return _unknown(unicode)
    return f"{_rate_percent(value, coarse=bool(rate.get('coarse')))}/day"


def _rate_percent(value: float, *, coarse: bool) -> str:
    if value <= 0:
        return "0%"
    if coarse:
        return "~<1%" if value < 1 else f"~{value:,.0f}%"
    if value < 0.1:
        return "<0.1%"
    # 9.95 and up would round to a two-digit "10.0".
    return f"{value:.1f}%" if value < 9.95 else f"{value:,.0f}%"


def _safe_limit_text(value: float) -> str:
    """Round a limit down, so using exactly the displayed rate is still safe."""
    if value >= 10:
        return f"{math.floor(value):,}%"
    tenths = math.floor(value * 10)
    return f"{tenths / 10:.1f}%" if tenths else "0%"


def _rate_style(rate: Mapping[str, Any]) -> str:
    if not _number(rate.get("percent_per_day")):
        return _DIM
    ratio = _number(rate.get("budget_ratio"))
    if ratio is None:
        return ""
    if ratio <= 1.0 + _RATIO_EPSILON:
        return _GREEN
    return _AMBER if ratio <= _AMBER_RATIO + _RATIO_EPSILON else _RED


def _period_label(seconds: object) -> str:
    value = _number(seconds) or 0.0
    minutes = round(value / 60)
    if minutes < 60:
        return f"{minutes}m"
    if value <= 48 * _HOUR:
        return f"{round(value / _HOUR)}h"
    days = value / _DAY
    if days >= 9.95:
        return f"{days:.0f}d"
    return f"{days:.1f}".removesuffix(".0") + "d"


def time_left_text(seconds: float) -> str:
    """Like a period label, but precise enough to act on in the last hours."""
    if seconds < 60:
        return "<1m"
    hours = seconds / _HOUR
    if round(seconds / 60) >= 60 and hours < 9.95:
        return f"{hours:.1f}".removesuffix(".0") + "h"
    return _period_label(seconds)


def clock_text(ts: float, *, now_ts: float, timezone: tzinfo) -> str:
    """Return a short local day and time for an instant after *now_ts*."""
    when = datetime.fromtimestamp(ts, timezone)
    # A weekday alone would be ambiguous a week or more ahead.
    day = f"{when:%a}" if ts - now_ts < _WEEK else f"{when:%b} {when.day}"
    return f"{day} {when:%H:%M}"


def _rates(burn: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    rates = burn.get("rates")
    if not isinstance(rates, list):
        return []
    return [rate for rate in rates if isinstance(rate, Mapping)]


def _unknown(unicode: bool) -> str:
    return "—" if unicode else "-"


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


__all__ = [
    "BURN_FORECAST_STYLES",
    "burn_cell",
    "burn_detail_lines",
    "burn_forecast_style",
    "burn_rates_line",
    "burn_verdict",
    "burn_verdict_text",
    "burned_text",
    "clock_text",
    "time_left_text",
    "usage_query_ts",
]
