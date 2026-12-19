"""Rich single-provider allowance history and forensic Drilldown renderer."""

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
from sase.stats.render.usage_charts import (
    usage_band_chart,
    usage_left_style,
    usage_left_text,
)
from sase.stats.usage.models import UsageStatsView


def render_usage_drilldown(
    view: UsageStatsView,
    ctx: RenderContext,
    *,
    focused_window: str | None = None,
) -> RenderableType:
    """Render the provider header, hero chart, windows, cycles, and correlation."""
    provider_id = view.drilldown_provider or "unknown"
    provider = next(
        (item for item in view.providers if str(item.get("provider")) == provider_id),
        {},
    )
    windows = [
        item for item in provider.get("windows", []) if isinstance(item, Mapping)
    ]
    focused = _focus_window(windows, view.query.windows, focused_window=focused_window)
    parts: list[RenderableType] = [
        _header(view, provider, provider_id, focused, ctx=ctx),
        _windows_table(windows, focused, ctx=ctx, highlight=focused_window is not None),
    ]
    if focused:
        chart = usage_band_chart(focused, ctx, provider=provider_id, rows=8)
        parts.append(
            Panel(
                chart,
                title=f"{focused.get('label') or focused.get('key')} · peak % used",
                border_style="dim",
            )
        )
    else:
        parts.append(
            Text(
                "No allowance history or live values for this provider in range.",
                style="dim",
            )
        )
    ledger = _cycle_ledger(focused)
    activity = _local_activity(view)
    if activity is not None and ctx.width >= 108:
        columns = Table.grid(expand=True, padding=(0, 1))
        columns.add_column(ratio=3)
        columns.add_column(ratio=2)
        columns.add_row(ledger, activity)
        parts.append(columns)
    else:
        parts.append(ledger)
        if activity is not None:
            parts.append(activity)
    return Group(*parts)


def _header(
    view: UsageStatsView,
    provider: Mapping[str, Any],
    provider_id: str,
    focused: Mapping[str, Any] | None,
    *,
    ctx: RenderContext | None = None,
) -> Panel:
    details = Text()
    badge = provider_emoji_badge(provider_id) if (ctx is None or ctx.unicode) else None
    if badge:
        details.append(f"{badge} ")
    details.append(provider_id, style=provider_name_style(provider_id))
    details.append(f" · {view.query.range.display_label}")
    if provider.get("plan"):
        details.append(f" · {provider['plan']}")
    disable = view.disables.get(provider_id)
    if disable:
        details.append(
            f" · disabled ({disable.get('mode') or 'active'})", style="yellow"
        )
        if disable.get("expires_at"):
            details.append(f" until {disable['expires_at']}", style="dim")
    details.append(f" · machine {view.machine} · {view.timezone}", style="dim")
    if focused:
        current = _mapping(focused.get("current"))
        stats = _mapping(focused.get("range_stats"))
        remaining = _number(current.get("remaining_percent"))
        if remaining is None:
            details.append("\nNow: no live observation", style="dim")
        else:
            details.append("\nNow: ")
            details.append(
                usage_left_text(100 - remaining), style=usage_left_style(remaining)
            )
            observed = current.get("observed_at")
            if observed is not None:
                details.append(f" · observed {observed}", style="dim")
        low = _number(stats.get("low_remaining_percent"))
        if low is not None:
            details.append(
                f" · Low in range: {low:.0f}% left", style=usage_left_style(low)
            )
        pace = _mapping(focused.get("pace"))
        classification = pace.get("classification") or pace.get("kind")
        if classification:
            details.append(f"\nPace: {classification}")
            if pace.get("pp_per_day") is not None:
                details.append(f" · {float(pace['pp_per_day']):.1f} pp/day")
            if pace.get("projected_exhaustion_ts"):
                details.append(
                    f" · projected exhaustion {pace['projected_exhaustion_ts']}"
                )
    coverage = view.coverage
    if not coverage.get("store_exists"):
        details.append("\nHistory starts with the next observation", style="yellow")
    return Panel(
        details, title="Provider Drilldown", border_style="dim", padding=(0, 1)
    )


def _windows_table(
    windows: list[Mapping[str, Any]],
    focused: Mapping[str, Any] | None,
    *,
    ctx: RenderContext | None = None,
    highlight: bool = False,
) -> Table | Text:
    if not windows:
        return Text("No windows available.", style="dim")
    use_unicode = True if ctx is None else ctx.unicode
    table = Table(title="Windows · independent allowances", expand=True)
    table.add_column("Window")
    table.add_column("Now left", justify="right", no_wrap=True)
    table.add_column("Low", justify="right", no_wrap=True)
    table.add_column("Burn", justify="right", no_wrap=True)
    table.add_column("Resets", justify="right")
    table.add_column("Samples", justify="right")
    for window in windows:
        current = _mapping(window.get("current"))
        stats = _mapping(window.get("range_stats"))
        remaining = _number(current.get("remaining_percent"))
        low = _number(stats.get("low_remaining_percent"))
        window_key = str(window.get("key") or "")
        row_meta = (
            Style.from_meta({"usage_window": window_key})
            if window_key
            else Style.null()
        )
        is_focused = window is focused
        label = Text()
        marker = ("▸ " if use_unicode else "> ") if is_focused else "  "
        label.append(marker, style="bold" if is_focused else "")
        label.append(str(window.get("label") or window.get("key") or "—"))
        if is_focused and highlight:
            label.stylize("on #253044")
        label.stylize(row_meta)
        now_cell = Text(
            usage_left_text(100 - remaining) if remaining is not None else "—",
            style=usage_left_style(remaining) if remaining is not None else "dim",
        )
        now_cell.stylize(row_meta)
        low_cell = Text(
            f"{low:.0f}%" if low is not None else "—",
            style=usage_left_style(low) if low is not None else "dim",
        )
        low_cell.stylize(row_meta)
        burn_cell = Text(f"{float(stats.get('burned_pp') or 0):.1f} pp", style=row_meta)
        resets_cell = Text(str(stats.get("reset_count", 0)), style=row_meta)
        samples_cell = Text(
            str(stats.get("sampled_bins", stats.get("sample_count", "—"))),
            style=row_meta,
        )
        table.add_row(
            label,
            now_cell,
            low_cell,
            burn_cell,
            resets_cell,
            samples_cell,
        )
    return table


def _focus_window(
    windows: list[Mapping[str, Any]],
    requested: tuple[str, ...],
    *,
    focused_window: str | None = None,
) -> Mapping[str, Any] | None:
    if focused_window is not None:
        for window in windows:
            if str(window.get("key")) == focused_window:
                return window
    if requested:
        for window in windows:
            if str(window.get("key")) in requested:
                return window
    for window in windows:
        if window.get("headline") or window.get("is_headline"):
            return window
    return next(iter(windows), None)


def _cycle_ledger(window: Mapping[str, Any] | None) -> Table | Text:
    if window is None:
        return Text("No reset-cycle evidence.", style="dim")
    cycles = [item for item in window.get("cycles", []) if isinstance(item, Mapping)]
    neighbours = [
        item for item in window.get("low_neighbours", []) if isinstance(item, Mapping)
    ]
    table = Table(title="Reset Cycles & Low Incidents", expand=True)
    table.add_column("Evidence")
    table.add_column("Time")
    table.add_column("Used")
    table.add_column("Detail")
    for point in neighbours:
        label = str(point.get("kind") or point.get("role") or "observation")
        used = _number(point.get("used_percent"))
        table.add_row(
            label,
            _time(point.get("observed_at")),
            f"{used:.1f}%" if used is not None else "—",
            str(point.get("note") or ""),
        )
    for cycle in cycles:
        start = cycle.get("cycle_start_ts") or cycle.get("start_ts")
        status = (
            "active"
            if cycle.get("active")
            else str(cycle.get("reset_kind") or "completed")
        )
        peak = _number(cycle.get("peak_used_percent"))
        detail = f"{float(cycle.get('burned_pp') or 0):.1f} pp burned"
        if cycle.get("first_exhausted_ts"):
            detail += " · cap hit"
        elif cycle.get("actual_reset_ts"):
            detail += " · reset"
        table.add_row(
            status, _time(start), f"{peak:.1f}%" if peak is not None else "—", detail
        )
    if not cycles and not neighbours:
        return Text("No reset or low-incident evidence in range.", style="dim")
    return table


def _local_activity(view: UsageStatsView) -> Panel | None:
    activity = view.local_activity
    if not isinstance(activity, Mapping):
        return None
    totals = _mapping(activity.get("totals"))
    lines = [
        f"Local activity on {activity.get('machine') or view.machine} (correlation, not billing)"
    ]
    if totals:
        lines.append(
            "Runs: "
            + ", ".join(f"{key} {value}" for key, value in sorted(totals.items()))
        )
    projects = [
        item for item in activity.get("projects", []) if isinstance(item, Mapping)
    ]
    if projects:
        lines.append(
            "Projects: "
            + ", ".join(
                f"{item.get('label') or item.get('key')} ({item.get('runs', 0)})"
                for item in projects
            )
        )
    tokens = _mapping(activity.get("tokens"))
    if tokens:
        lines.append(
            "Tokens: "
            + ", ".join(
                f"{key.rsplit('_', 2)[-2]} {value:,.0f}"
                for key, value in tokens.items()
            )
        )
    return Panel("\n".join(lines), title="Local Activity", border_style="dim")


def _time(value: object) -> str:
    if isinstance(value, (int, float)):
        return f"{float(value):.0f}"
    return str(value or "—")


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _number(value: object) -> float | None:
    return (
        float(value)
        if isinstance(value, (int, float)) and not isinstance(value, bool)
        else None
    )


__all__ = ["render_usage_drilldown"]
