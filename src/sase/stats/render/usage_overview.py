"""Rich Overview renderer for the shared subscription Usage report."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from itertools import zip_longest
from typing import Any

from rich.cells import cell_len
from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.style import Style
from rich.table import Table
from rich.text import Text

from sase.integrations.provider_badges import provider_emoji_badge
from sase.integrations.provider_palette import (
    provider_bar_style,
    provider_idle_bar_style,
    provider_name_style,
)
from sase.stats.render.context import RenderContext
from sase.stats.render.primitives import format_duration
from sase.stats.render.usage_burn import (
    BURN_FORECAST_STYLES,
    burn_cell,
    burn_forecast_style,
    burn_rates_line,
    burn_verdict,
    burned_text,
    time_left_text,
    usage_query_ts,
)
from sase.stats.render.usage_charts import (
    usage_axis_lines,
    usage_chart_legend,
    usage_forecast_chart,
    usage_left_style,
    usage_left_text,
)
from sase.stats.render.usage_timeline import (
    UsageTimeAxis,
    usage_axis,
    usage_timeline,
)
from sase.stats.usage.models import UsageStatsView

_CHART_ROWS = 4
_COLUMN_GAP = 2
_LEFT_COLUMN = 2
_MIN_ALLOWANCE = 20
# Below this page width each allowance is stacked over its full-width chart.
_MIN_TABLE_WIDTH = 76
_MIN_CHART_WIDTH = 16
_WEEK = 7 * 86_400.0


def render_usage_overview(
    view: UsageStatsView,
    ctx: RenderContext,
    *,
    selected_provider: str | None = None,
) -> RenderableType:
    """Render the allowance charts first, then KPIs and what remains to explain."""
    page = _page(view, ctx, selected_provider=selected_provider)
    charts = _charts(page)
    return Group(
        _title(view),
        _coverage_banner(view, ctx),
        *charts.lines,
        _kpi_cards(view, ctx),
        _legend(ctx, charts),
    )


def _title(view: UsageStatsView) -> Text:
    return Text(
        f"Usage · {view.group_by.title()} windows · {view.query.range.display_label}",
        style="bold",
    )


def _coverage_banner(view: UsageStatsView, ctx: RenderContext) -> Text:
    coverage = view.coverage
    if not coverage.get("store_exists"):
        message = (
            "History starts with the next observation · live Now values are available"
        )
        style = "yellow" if ctx.color else ""
    else:
        started = coverage.get("history_started_ts") or coverage.get(
            "selected_earliest_sample_ts"
        )
        message = "Forward-only allowance history"
        if isinstance(started, (int, float)):
            message += f" · earliest selected sample {format_duration(max(0, view.query.range.end_ts - started))} ago"
        if coverage.get("truncated_before_ts"):
            message += " · older history truncated"
        style = "dim"
    if view.history_only_providers:
        message += " · History only: " + ", ".join(view.history_only_providers)
    return Text(message, style=style)


def _kpi_cards(view: UsageStatsView, ctx: RenderContext) -> Table:
    summary = view.summary
    tightest = _mapping(summary.get("tightest_now"))
    lowest = _mapping(summary.get("lowest_in_range"))
    fastest = _mapping(summary.get("fastest_burn"))
    counts = _mapping(summary.get("event_counts"))
    coverage = _mapping(summary.get("coverage_and_events"))
    events = int(counts.get("cap_hits", 0) or 0) + int(counts.get("anomalies", 0) or 0)
    cards: list[RenderableType] = [
        _kpi(
            "Tightest Now",
            _left_kpi(tightest, "remaining_percent"),
            _scope(tightest),
            style=_left_color(tightest, "remaining_percent"),
        ),
        _kpi(
            "Low in Range",
            _left_kpi(lowest, "low_remaining_percent"),
            _scope(lowest),
            style=_left_color(lowest, "low_remaining_percent"),
        ),
        _kpi("Fastest Burn", _burn_kpi(fastest), _scope(fastest), style="bold #FF87D7"),
        _kpi(
            "Coverage & Events",
            f"{events} events",
            f"{coverage.get('history_days') or '—'}d retained · {counts.get('resets', 0)} resets",
            style="bold #5FD7AF",
        ),
    ]
    columns = 4 if ctx.width >= 100 else 2 if ctx.width >= 76 else 1
    grid = Table.grid(expand=True, padding=(0, 1))
    for _ in range(columns):
        grid.add_column(ratio=1)
    for start in range(0, len(cards), columns):
        row = cards[start : start + columns]
        while len(row) < columns:
            row.append(Text())
        grid.add_row(*row)
    return grid


def _kpi(label: str, value: str, detail: str, *, style: str) -> Panel:
    body = Text()
    body.append(value, style=style)
    if detail:
        body.append("\n" + detail, style="dim")
    return Panel(body, title=label, border_style="dim", padding=(0, 1))


def _left_kpi(item: Mapping[str, Any], key: str) -> str:
    value = _numeric(item.get(key))
    if value is None:
        return "—"
    return usage_left_text(100.0 - value)


def _left_color(item: Mapping[str, Any], key: str) -> str:
    value = _numeric(item.get(key))
    if value is None:
        return "dim"
    return usage_left_style(value)


def _burn_kpi(item: Mapping[str, Any]) -> str:
    if not item:
        return "—"
    return f"{burned_text(item.get('burned_pp'))} burned"


def _scope(item: Mapping[str, Any]) -> str:
    if not item:
        return "No observations in range"
    return f"{item.get('provider', '—')} · {item.get('window_key', '—')}"


@dataclass(frozen=True, slots=True)
class _Row:
    """One charted allowance and the cells that do not depend on layout."""

    provider_id: str
    provider: Mapping[str, Any]
    window: Mapping[str, Any]
    burn: Text
    secondary: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Page:
    """What every row on the page shares."""

    view: UsageStatsView
    ctx: RenderContext
    now_ts: float
    rows: tuple[_Row, ...]
    selected_provider: str | None

    def axis(self, width: int) -> UsageTimeAxis | None:
        query_range = self.view.query.range
        return usage_axis(
            [row.window for row in self.rows],
            range_start_ts=query_range.start_ts,
            range_end_ts=query_range.end_ts,
            now_ts=self.now_ts,
            all_time=query_range.start_ts <= 0,
            width=width,
            timezone=self.ctx.timezone,
        )

    @property
    def live(self) -> bool:
        return any(
            _mapping(row.window.get("burn")).get("outlook") is not None
            for row in self.rows
        )


@dataclass(frozen=True, slots=True)
class _ChartSection:
    """The printed charts, and what the footer still has to explain."""

    lines: list[Text]
    has_chart: bool = False
    has_legend: bool = False


def _page(
    view: UsageStatsView, ctx: RenderContext, *, selected_provider: str | None
) -> _Page:
    now_ts = usage_query_ts(view, ctx)
    rows: list[_Row] = []
    for provider in view.providers:
        windows = [
            item for item in provider.get("windows", []) if isinstance(item, Mapping)
        ]
        for window in _select_windows(provider, windows, view.group_by):
            rows.append(
                _Row(
                    provider_id=str(provider.get("provider") or "unknown"),
                    provider=provider,
                    window=window,
                    burn=burn_cell(
                        window,
                        now_ts=now_ts,
                        fallback=_burn_fallback(provider),
                        unicode=ctx.unicode,
                    ),
                    secondary=_secondary_chips(ctx, provider, window, view.group_by),
                )
            )
    return _Page(view, ctx, now_ts, tuple(rows), selected_provider)


def _charts(page: _Page) -> _ChartSection:
    if not page.rows:
        message = "No allowance observations match this range and filter."
        return _ChartSection([Text(message, style="dim")])
    widths = _column_widths(page)
    if widths is None:
        return _stacked_charts(page)
    return _table_charts(page, widths)


# --- wide layout: one five-line row per allowance ----------------------------


def _column_widths(page: _Page) -> tuple[int, int, int, int] | None:
    """Give Trend everything the other columns do not need.

    Returns None when a chart beside the numbers would be too narrow to read.
    """
    width = page.ctx.width
    if width < _MIN_TABLE_WIDTH:
        return None
    natural = max(
        cell_len(line.plain) for row in page.rows for line in _allowance(page, row)
    )
    # Which resets stay uncharted depends on the chart width, which is not known
    # yet, so leave room for the largest count each window could print.
    left = max(
        cell_len(line.plain)
        for row in page.rows
        for line in _left_lines(
            page.ctx, row.window, hidden_resets=len(row.window.get("cycles") or ())
        )
    )
    burn = max(
        cell_len("Burn rate"),
        *(cell_len(line) for row in page.rows for line in row.burn.plain.split("\n")),
    )
    allowance = max(_MIN_ALLOWANCE, min(natural, width // 4))
    trend = width - allowance - left - burn - 3 * _COLUMN_GAP
    if trend < _MIN_CHART_WIDTH:
        return None
    return allowance, trend, left, burn


def _table_charts(page: _Page, widths: tuple[int, int, int, int]) -> _ChartSection:
    allowance_width, trend_width, _, _ = widths
    axis = page.axis(trend_width)
    trend_title, has_legend = _trend_title(page, trend_width, has_axis=axis is not None)
    ctx = page.ctx
    headings = (
        Text("Allowance", style="bold"),
        trend_title,
        Text("Left", style="bold"),
        Text("Burn rate", style="bold"),
    )
    lines = [_joined(headings, widths, ctx)]
    # The cells right of the axis are empty, so a note may run on past Trend.
    indent = Text(" " * (allowance_width + _COLUMN_GAP))
    lines.extend(
        _fitted(indent + line, ctx.width, ctx) for line in _axis_lines(page, axis)
    )
    for row in page.rows:
        chart, hidden_resets = _chart(page, row, axis)
        allowance = _allowance(page, row, width=allowance_width)
        left = _left_lines(ctx, row.window, hidden_resets=hidden_resets)
        burn = row.burn.split("\n", allow_blank=True)
        # The line under a chart separates it from the next one.
        height = max(len(chart), len(allowance), len(left)) + 1
        trend = [*chart, *(Text() for _ in range(height - 1 - len(chart)))]
        trend.append(_secondary_line(row.secondary, trend_width, ctx))
        cells = zip_longest(allowance, trend, left, burn, fillvalue=Text())
        lines.extend(_joined(line, widths, ctx, meta=_row_meta(row)) for line in cells)
    return _ChartSection(lines, has_chart=axis is not None, has_legend=has_legend)


def _joined(
    cells: tuple[Text, ...],
    widths: tuple[int, ...],
    ctx: RenderContext,
    *,
    meta: Style | None = None,
) -> Text:
    """Join cells padded to explicit widths; only Left is right-aligned."""
    line = Text(no_wrap=True, overflow="crop")
    for index, (cell, width) in enumerate(zip(cells, widths, strict=True)):
        if index:
            line.append(" " * _COLUMN_GAP)
        fitted = _fitted(cell, width, ctx)
        padding = " " * (width - cell_len(fitted.plain))
        if index == _LEFT_COLUMN:
            line.append(padding)
        line.append_text(fitted)
        if index != _LEFT_COLUMN:
            line.append(padding)
    if meta is not None:
        line.stylize(meta)
    return line


def _fitted(text: Text, width: int, ctx: RenderContext) -> Text:
    """Return a copy of *text* cut to *width*, marking the cut where possible."""
    fitted = text.copy()
    fitted.no_wrap = True
    fitted.truncate(width, overflow="ellipsis" if ctx.unicode else "crop")
    return fitted


# --- narrow layout: every allowance uses the full width ----------------------


def _stacked_charts(page: _Page) -> _ChartSection:
    ctx = page.ctx
    axis = page.axis(ctx.width)
    title, has_legend = _trend_title(page, ctx.width, has_axis=axis is not None)
    lines = [title, *_axis_lines(page, axis)]
    for row in page.rows:
        chart, hidden_resets = _chart(page, row, axis)
        heading = _provider_name(page, row)
        heading.append(_bullet(ctx)).append(_window_label(ctx, row.window))
        rates = burn_rates_line(row.window, unicode=ctx.unicode)
        if not _mapping(row.window.get("burn")).get("rates"):
            rates = Text(_burn_fallback(row.provider), style="dim")
        block = [heading, _stacked_numbers(page, row, hidden_resets), *chart, rates]
        if row.secondary:
            block.append(_secondary_line(row.secondary, ctx.width, ctx))
        block.append(Text())
        # Pad to the page edge so that a click anywhere on the block counts.
        for line in block:
            fitted = _fitted(line, ctx.width, ctx)
            fitted.pad_right(ctx.width - cell_len(fitted.plain))
            fitted.stylize(_row_meta(row))
            lines.append(fitted)
    return _ChartSection(lines, has_chart=axis is not None, has_legend=has_legend)


def _stacked_numbers(page: _Page, row: _Row, hidden_resets: int) -> Text:
    """Return level, low, and verdict, then as much of the reset as fits."""
    ctx = page.ctx
    parts = _left_lines(ctx, row.window, hidden_resets=hidden_resets)
    parts.append(burn_verdict(row.window, now_ts=page.now_ts, unicode=ctx.unicode))
    line = Text(_bullet(ctx)).join(parts)
    for reset in _reset_texts(page, row.window):
        candidate = line + Text(_bullet(ctx)) + reset
        if cell_len(candidate.plain) <= ctx.width:
            return candidate
    return line


# --- cells -------------------------------------------------------------------


def _trend_title(page: _Page, width: int, *, has_axis: bool) -> tuple[Text, bool]:
    """Return the chart heading, with the legend beside it when it fits."""
    title = Text("Trend", style="bold")
    if not has_axis:
        return title, False
    full = Text.assemble(
        title,
        " ",
        usage_chart_legend(page.ctx, forecast_styles=BURN_FORECAST_STYLES),
        no_wrap=True,
    )
    return (full, True) if cell_len(full.plain) <= width else (title, False)


def _axis_lines(page: _Page, axis: UsageTimeAxis | None) -> tuple[Text, ...]:
    """Return the shared axis, or one note when there is nothing to chart."""
    if axis is not None:
        return usage_axis_lines(axis, page.ctx)
    message = (
        "The chart starts with the next reading."
        if page.live
        else "No readings in this range."
    )
    return (Text(message, style="dim"),)


def _chart(
    page: _Page, row: _Row, axis: UsageTimeAxis | None
) -> tuple[tuple[Text, ...], int]:
    """Return one allowance's chart and how many resets it had to leave out."""
    if axis is None:
        return (), 0
    timeline = usage_timeline(row.window, axis)
    outlook = _mapping(_mapping(row.window.get("burn")).get("outlook"))
    fill = (
        provider_idle_bar_style(row.provider_id)
        if outlook.get("state") == "idle"
        else provider_bar_style(row.provider_id)
    )
    chart = usage_forecast_chart(
        timeline,
        page.ctx,
        rows=_CHART_ROWS,
        fill_style=fill,
        forecast_style=burn_forecast_style(row.window, now_ts=page.now_ts),
    )
    return chart, timeline.hidden_resets


def _allowance(page: _Page, row: _Row, *, width: int | None = None) -> list[Text]:
    """Return the provider, its window, and when it resets.

    Without *width*, every line has its natural length. With one, the reset
    drops its countdown before it would be cut.
    """
    indent = "  " if page.selected_provider is not None else ""
    label = Text(indent + _window_label(page.ctx, row.window))
    resets = [Text(indent) + text for text in _reset_texts(page, row.window)]
    reset = resets[0]
    if width is not None and cell_len(reset.plain) > width:
        reset = resets[-1]
    return [_provider_name(page, row), label, reset]


def _provider_name(page: _Page, row: _Row) -> Text:
    ctx, view, provider_id = page.ctx, page.view, row.provider_id
    is_selected = page.selected_provider == provider_id
    name = Text()
    if page.selected_provider is not None:
        marker = ("▸ " if ctx.unicode else "> ") if is_selected else "  "
        name.append(marker, style="bold" if is_selected else "")
    badge = provider_emoji_badge(provider_id) if ctx.unicode else None
    if badge:
        name.append(f"{badge} ")
    name.append(provider_id, style=provider_name_style(provider_id))
    if view.disables.get(provider_id):
        name.append(" [disabled]", style="dim")
    if provider_id in view.history_only_providers:
        name.append(" [history only]", style="dim")
    if is_selected:
        name.stylize("on #253044")
    return name


def _window_label(ctx: RenderContext, window: Mapping[str, Any]) -> str:
    return str(window.get("label") or window.get("key") or _unknown(ctx))


def _reset_texts(page: _Page, window: Mapping[str, Any]) -> list[Text]:
    """Return when the allowance resets, longest form first."""
    outlook = _mapping(_mapping(window.get("burn")).get("outlook"))
    current = _mapping(window.get("current"))
    reset_ts = _numeric(outlook.get("reset_ts"))
    if reset_ts is None and not current.get("reset_passed"):
        reset_ts = _numeric(current.get("resets_at"))
    if reset_ts is None or reset_ts <= page.now_ts:
        return [Text("no reset time", style="dim")]
    seconds = reset_ts - page.now_ts
    when = datetime.fromtimestamp(reset_ts, page.ctx.timezone)
    # A weekday alone would be ambiguous a week or more ahead.
    day = f"{when:%a}" if seconds < _WEEK else f"{when:%b} {when.day}"
    short = f"resets {day} {when:%H:%M}"
    full = f"{short}{_bullet(page.ctx)}{time_left_text(seconds)}"
    return [Text(full, style="dim"), Text(short, style="dim")]


def _left_lines(
    ctx: RenderContext, window: Mapping[str, Any], *, hidden_resets: int
) -> list[Text]:
    """Return what is left now, the low in range, and any uncharted resets."""
    current = _mapping(window.get("current"))
    used = _numeric(current.get("used_percent"))
    remaining = _numeric(current.get("remaining_percent"))
    lines = [
        Text(
            usage_left_text(used) if used is not None else _unknown(ctx),
            style=usage_left_style(remaining) if remaining is not None else "dim",
        )
    ]
    peak = _numeric(_mapping(window.get("range_stats")).get("peak_used_percent"))
    if peak is not None:
        low = usage_left_text(peak).removesuffix(" left")
        lines.append(Text(f"low {low}", style="dim"))
    if hidden_resets:
        lines.append(Text(f"{hidden_resets} resets", style="dim"))
    return lines


def _burn_fallback(provider: Mapping[str, Any]) -> str:
    return "history only" if provider.get("has_history") else "live only"


def _row_meta(row: _Row) -> Style:
    return Style.from_meta({"usage_provider": row.provider_id})


def _bullet(ctx: RenderContext) -> str:
    return " · " if ctx.unicode else " | "


def _unknown(ctx: RenderContext) -> str:
    return "—" if ctx.unicode else "-"


def _select_windows(
    provider: Mapping[str, Any], windows: list[Mapping[str, Any]], group: str
) -> list[Mapping[str, Any]]:
    if group == "all":
        return windows
    matches = [window for window in windows if _window_group(window) == group]
    if matches:
        return matches if group == "session" else matches[:1]
    headline = provider.get("headline_window_key")
    selected = next(
        (window for window in windows if window.get("key") == headline), None
    )
    return [selected] if selected else windows[:1]


def _window_group(window: Mapping[str, Any]) -> str:
    key = str(window.get("key", "")).lower()
    label = str(window.get("label", "")).lower()
    period = str(window.get("period_kind", "")).lower()
    if (
        window.get("weekly_all")
        or period == "weekly"
        or "week" in key
        or "week" in label
    ):
        return "weekly"
    if period in {"session", "five_hour", "5h"} or "5h" in key or "session" in key:
        return "session"
    return "all"


def _secondary_chips(
    ctx: RenderContext,
    provider: Mapping[str, Any],
    primary: Mapping[str, Any],
    group: str,
) -> tuple[str, ...]:
    """Return the low windows the weekly lens would otherwise hide."""
    if group != "weekly":
        return ()
    chips: list[str] = []
    for window in provider.get("windows", []):
        if not isinstance(window, Mapping) or window is primary:
            continue
        stats = _mapping(window.get("range_stats"))
        low = _numeric(stats.get("low_remaining_percent"))
        current = _mapping(window.get("current"))
        remaining = _numeric(current.get("remaining_percent"))
        if (low is not None and low < 20) or (remaining is not None and remaining < 20):
            current_left = (
                usage_left_text(100 - remaining)
                if remaining is not None
                else _unknown(ctx)
            )
            label = _window_label(ctx, window)
            # When a secondary window triggered on a past low but has since
            # recovered above 20% left, name the low explicitly.
            if low is not None and low < 20 and (remaining is None or remaining >= 20):
                low_left = usage_left_text(100 - low)
                chips.append(f"{label}: {current_left} (low {low_left})")
            else:
                chips.append(f"{label}: {current_left}")
    return tuple(chips)


def _secondary_line(chips: tuple[str, ...], width: int, ctx: RenderContext) -> Text:
    """Fit the low secondary windows on one line, counting any left out."""
    if not chips:
        return Text()
    for shown in range(len(chips), 0, -1):
        more = f" +{len(chips) - shown} more" if shown < len(chips) else ""
        line = Text(_bullet(ctx).join(chips[:shown]))
        if shown == 1:
            line = _fitted(line, max(1, width - len(more)), ctx)
        if cell_len(line.plain) + len(more) <= width:
            break
    line.append(more)
    line.stylize("yellow")
    return line


def _legend(ctx: RenderContext, charts: _ChartSection) -> Text:
    """Explain only what the page does not already say beside the charts."""
    parts: list[Text] = []
    if charts.has_chart:
        if not charts.has_legend:
            parts.append(usage_chart_legend(ctx, forecast_styles=BURN_FORECAST_STYLES))
        parts.append(Text("dots are missing samples", style="dim"))
    parts.extend(
        Text(text, style="dim")
        for text in (
            "windows remain independent",
            "Burn rate: share of the allowance used per day at each period's average",
            "~ rough (under 2% seen)",
            "amber or red empties before reset",
        )
    )
    legend = Text(_bullet(ctx), style="dim").join(parts)
    legend.no_wrap = False
    return legend


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _numeric(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


__all__ = ["render_usage_overview"]
