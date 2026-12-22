"""Rich Overview renderer for the shared subscription Usage report."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.style import Style
from rich.table import Table
from rich.text import Text

from sase.integrations.provider_badges import provider_emoji_badge
from sase.integrations.provider_palette import provider_name_style
from sase.stats.render.context import RenderContext
from sase.stats.render.primitives import format_duration
from sase.stats.render.usage_burn import burn_cell, burned_text, usage_query_ts
from sase.stats.render.usage_charts import (
    usage_band_chart,
    usage_left_style,
    usage_left_text,
)
from sase.stats.usage.models import UsageStatsView


def render_usage_overview(
    view: UsageStatsView,
    ctx: RenderContext,
    *,
    selected_provider: str | None = None,
) -> RenderableType:
    """Render KPIs, provider trends, coverage, and the unit legend."""
    parts: list[RenderableType] = [
        _title(view),
        _coverage_banner(view, ctx),
        _kpi_cards(view, ctx),
        _provider_table(view, ctx, selected_provider=selected_provider),
        _legend(ctx),
    ]
    return Group(*parts)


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


def _provider_table(
    view: UsageStatsView,
    ctx: RenderContext,
    *,
    selected_provider: str | None = None,
) -> Table | Text:
    rows: list[tuple[str, Mapping[str, Any], Mapping[str, Any]]] = []
    group = view.group_by
    for provider_data in view.providers:
        provider_id = str(provider_data.get("provider") or "unknown")
        windows = [
            w for w in provider_data.get("windows", []) if isinstance(w, Mapping)
        ]
        chosen = _select_windows(provider_data, windows, group)
        for window in chosen:
            rows.append((provider_id, provider_data, window))
    if not rows:
        return Text(
            "No allowance observations match this range and filter.", style="dim"
        )

    table = Table(
        title="Providers · peak % used by time bucket", expand=True, show_lines=False
    )
    table.add_column("Provider", no_wrap=True)
    table.add_column("Window", overflow="fold")
    table.add_column("Left now", justify="right", no_wrap=True)
    table.add_column("Trend", overflow="crop")
    table.add_column("Low", justify="right", no_wrap=True)
    table.add_column("Burn rate", no_wrap=True)
    now_ts = usage_query_ts(view, ctx)
    for provider_id, provider, window in rows:
        is_selected = selected_provider is not None and provider_id == selected_provider
        row_meta = Style.from_meta({"usage_provider": provider_id})
        name = Text()
        if selected_provider is not None:
            marker = ("▸ " if ctx.unicode else "> ") if is_selected else "  "
            name.append(marker, style="bold" if is_selected else "")
        badge = provider_emoji_badge(provider_id) if ctx.unicode else None
        if badge:
            name.append(f"{badge} ")
        name.append(provider_id, style=provider_name_style(provider_id))
        disable = view.disables.get(provider_id)
        if disable:
            name.append(" [disabled]", style="dim")
        if provider_id in view.history_only_providers:
            name.append(" [history only]", style="dim")
        if is_selected:
            name.stylize("on #253044")
        name.stylize(row_meta)
        current = _mapping(window.get("current"))
        stats = _mapping(window.get("range_stats"))
        used = _numeric(current.get("used_percent"))
        remaining = _numeric(current.get("remaining_percent"))
        left = usage_left_text(used) if used is not None else "—"
        low_used = _numeric(stats.get("peak_used_percent"))
        low = usage_left_text(low_used) if low_used is not None else "—"
        window_cell = Text(
            str(window.get("label") or window.get("key") or "—"),
            style=row_meta,
        )
        left_cell = Text(
            left,
            style=usage_left_style(remaining) if remaining is not None else "dim",
        )
        left_cell.stylize(row_meta)
        chart_cell = usage_band_chart(
            window,
            ctx,
            provider=provider_id,
            rows=3,
            max_width=_overview_trend_budget(ctx.width),
            warn_percent=getattr(view, "warn_percent", None),
            critical_percent=getattr(view, "critical_percent", None),
        )
        chart_cell.stylize(row_meta)
        low_cell = Text(
            low,
            style=usage_left_style(100.0 - low_used) if low_used is not None else "dim",
        )
        low_cell.stylize(row_meta)
        rate_cell = burn_cell(
            window,
            now_ts=now_ts,
            fallback="history only" if provider.get("has_history") else "live only",
            unicode=ctx.unicode,
        )
        rate_cell.stylize(row_meta)
        table.add_row(
            name,
            window_cell,
            left_cell,
            chart_cell,
            low_cell,
            rate_cell,
        )
        secondary = _secondary_chips(provider, window, group)
        if secondary:
            table.add_row(
                Text("", style=row_meta),
                Text("low secondary", style=Style(dim=True) + row_meta),
                Text("", style=row_meta),
                Text(secondary, style=Style(color="yellow") + row_meta),
                Text("", style=row_meta),
                Text("", style=row_meta),
            )
    return table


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


def _overview_trend_budget(width: int) -> int:
    """Return the Trend cell chart budget for an Overview width tier."""
    if width >= 100:
        return 45
    if width >= 76:
        return 30
    return 15


def _secondary_chips(
    provider: Mapping[str, Any], primary: Mapping[str, Any], group: str
) -> str:
    if group != "weekly":
        return ""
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
                usage_left_text(100 - remaining) if remaining is not None else "—"
            )
            label = str(window.get("label") or window.get("key") or "—")
            # When a secondary window triggered on a past low but has since
            # recovered above 20% left, name the low explicitly.
            if low is not None and low < 20 and (remaining is None or remaining >= 20):
                low_left = usage_left_text(100 - low)
                chips.append(f"{label}: {current_left} (low {low_left})")
            else:
                chips.append(f"{label}: {current_left}")
    return " · ".join(chips)


def _legend(ctx: RenderContext) -> Text:
    arrow = "→" if ctx.unicode else "to"
    bullet = "·" if ctx.unicode else "|"
    return Text(
        f"% used (0% floor {arrow} 100% cap) {bullet} Left/Low are remaining capacity "
        f"{bullet} gaps are missing samples {bullet} windows remain independent "
        f"{bullet} Burn rate: share of the allowance used per day at each period's "
        f"average {bullet} ~ rough (under 2% seen) {bullet} amber or red empties "
        "before reset",
        style="dim",
    )


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _numeric(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


__all__ = ["render_usage_overview"]
