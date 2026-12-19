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
from datetime import UTC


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
    headline_key = (
        str(provider.get("headline_window_key"))
        if provider.get("headline_window_key")
        else None
    )
    focused = _focus_window(
        windows,
        view.query.windows,
        focused_window=focused_window,
        headline_window_key=headline_key,
    )
    parts: list[RenderableType] = [
        _header(view, provider, provider_id, focused, ctx=ctx),
        _windows_table(windows, focused, ctx=ctx, highlight=focused_window is not None),
    ]
    if focused:
        hero_width = max(15, ctx.width - 6)
        chart = usage_band_chart(
            focused,
            ctx,
            provider=provider_id,
            rows=8,
            max_width=hero_width,
            warn_percent=getattr(view, "warn_percent", None),
            critical_percent=getattr(view, "critical_percent", None),
        )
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
    ledger = _cycle_ledger(focused, ctx=ctx, timezone_name=view.timezone)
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
            details.append(
                f" until {_format_ts(disable.get('expires_at'), ctx, view.timezone)}",
                style="dim",
            )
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
                details.append(
                    f" · observed {_format_ts(observed, ctx, view.timezone)}",
                    style="dim",
                )
        low = _number(stats.get("low_remaining_percent"))
        if low is not None:
            details.append(
                f" · Low in range: {usage_left_text(100.0 - low)}",
                style=usage_left_style(low),
            )
        pace = _mapping(focused.get("pace"))
        classification = (
            pace.get("state") or pace.get("classification") or pace.get("kind")
        )
        if classification:
            details.append(f"\nPace: {classification}")
            if pace.get("pp_per_day") is not None:
                details.append(f" · {float(pace['pp_per_day']):.1f} pp/day")
            if pace.get("projected_exhaustion_ts"):
                details.append(
                    " · projected exhaustion "
                    f"{_format_ts(pace.get('projected_exhaustion_ts'), ctx, view.timezone)}"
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
            usage_left_text(100.0 - low) if low is not None else "—",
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
    headline_window_key: str | None = None,
) -> Mapping[str, Any] | None:
    if focused_window is not None:
        for window in windows:
            if str(window.get("key")) == focused_window:
                return window
    if requested:
        for window in windows:
            if str(window.get("key")) in requested:
                return window
    if headline_window_key:
        for window in windows:
            if str(window.get("key")) == headline_window_key:
                headline_candidate = window
                break
        else:
            headline_candidate = None
    else:
        headline_candidate = None
    # Pick the lowest in-range Low window, breaking ties via headline key.
    best: Mapping[str, Any] | None = None
    best_low: float | None = None
    for window in windows:
        stats = _mapping(window.get("range_stats"))
        low = _number(stats.get("low_remaining_percent"))
        if low is None:
            continue
        if best is None or (best_low is not None and low < best_low):
            best = window
            best_low = low
        elif best_low is not None and low == best_low and headline_candidate is window:
            best = window
    if best is not None:
        return best
    if headline_candidate is not None:
        return headline_candidate
    for window in windows:
        if window.get("headline") or window.get("is_headline"):
            return window
    return next(iter(windows), None)


_TOKEN_LABELS: dict[str, str] = {
    "sase_llm_input_tokens_total": "input",
    "sase_llm_output_tokens_total": "output",
    "sase_llm_cache_read_tokens_total": "cache read",
}


def _token_label(key: str) -> str:
    return _TOKEN_LABELS.get(key, key)


def _observation_detail(point: Mapping[str, Any]) -> str:
    note = point.get("note")
    if isinstance(note, str) and note:
        return note
    parts: list[str] = []
    roles = point.get("roles")
    if isinstance(roles, list) and any(isinstance(r, str) and r for r in roles):
        parts.append(", ".join(str(r) for r in roles if isinstance(r, str) and r))
    elif isinstance(point.get("role"), str) and point.get("role"):
        parts.append(str(point.get("role")))
    source = point.get("source")
    if isinstance(source, str) and source:
        parts.append(source)
    remaining = _number(point.get("remaining_percent"))
    if remaining is not None:
        parts.append(usage_left_text(100.0 - remaining))
    return " · ".join(parts)


def _cycle_ledger(
    window: Mapping[str, Any] | None,
    *,
    ctx: RenderContext | None = None,
    timezone_name: str | None = None,
) -> Table | Text:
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
            _format_ts(point.get("observed_at"), ctx, timezone_name),
            f"{used:.1f}%" if used is not None else "—",
            _observation_detail(point),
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
            status,
            _format_ts(start, ctx, timezone_name),
            f"{peak:.1f}%" if peak is not None else "—",
            detail,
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
                f"{_token_label(str(key))} {float(value):,.0f}"
                for key, value in tokens.items()
                if _number(value) is not None
            )
        )
    return Panel("\n".join(lines), title="Local Activity", border_style="dim")


def _format_ts(
    value: object,
    ctx: RenderContext | None,
    timezone_name: str | None,
) -> str:
    """Format numeric Unix timestamps in the render timezone."""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        try:
            from datetime import datetime, timezone
            from zoneinfo import ZoneInfo

            tzinfo = None
            if ctx is not None and getattr(ctx, "timezone", None) is not None:
                tzinfo = ctx.timezone
            elif timezone_name:
                try:
                    tzinfo = ZoneInfo(str(timezone_name))
                except Exception:
                    tzinfo = UTC
            else:
                tzinfo = UTC
            stamp = datetime.fromtimestamp(float(value), tzinfo)
            suffix = stamp.tzname() or ""
            rendered = stamp.strftime("%Y-%m-%d %H:%M")
            return f"{rendered} {suffix}".strip() if suffix else rendered
        except Exception:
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
