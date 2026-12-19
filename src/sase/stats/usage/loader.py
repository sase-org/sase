"""Offline usage-stats loader shared by the CLI and TUI."""

from __future__ import annotations

import socket
import time
from datetime import UTC, datetime
from typing import Any

from sase.core.time import get_timezone
from sase.stats.usage.models import (
    UsageStatsQuery,
    UsageStatsUnavailableError,
    UsageStatsUsageError,
    UsageStatsView,
)
from sase.stats.usage.query import build_usage_stats_request
from sase.stats.usage.view import build_coverage_summary, summarize_usage_providers

_TOKEN_METRICS = (
    "sase_llm_input_tokens_total",
    "sase_llm_output_tokens_total",
    "sase_llm_cache_read_tokens_total",
)


def load_usage_stats(
    query: UsageStatsQuery,
    *,
    now: float | None = None,
    machine: str | None = None,
) -> UsageStatsView:
    """Load one offline usage report without creating, migrating, or pruning."""
    from sase.config import get_local_machine_name
    from sase.llm_provider.provider_disable_peek import peek_active_provider_disables
    from sase.llm_provider.registry import registered_provider_names
    from sase.llm_provider.usage._facade import query_provider_usage_stats
    from sase.llm_provider.usage._probe_meta import usage_probe_floors
    from sase.llm_provider.usage.config import get_usage_metrics_settings
    from sase.llm_provider.usage.refresh import eligible_usage_providers
    from sase.project_display_names import load_project_display_snapshot

    current = time.time() if now is None else float(now)
    settings = get_usage_metrics_settings()
    try:
        eligible = tuple(eligible_usage_providers())
    except Exception:
        eligible = ()
    try:
        registered = tuple(registered_provider_names())
    except Exception:
        registered = ()
    try:
        floors = usage_probe_floors()
    except Exception:
        floors = None
    try:
        disables_snapshot = peek_active_provider_disables(now=current)
    except Exception:
        disables_snapshot = {}

    allowed = set(eligible) | set(registered)
    request = build_usage_stats_request(
        query,
        history_days=settings.history_days,
        cadence_seconds=settings.refresh_seconds,
        warn_percent=settings.warn_percent,
        critical_percent=settings.critical_percent,
        provider_min_intervals=dict(floors) if floors else None,
    )
    try:
        payload = query_provider_usage_stats(request, now=current)
    except ValueError as exc:
        raise UsageStatsUsageError(str(exc)) from exc
    except Exception as exc:
        raise UsageStatsUnavailableError(str(exc)) from exc
    if not isinstance(payload, dict):
        raise UsageStatsUnavailableError("usage stats payload is not an object")

    raw_providers = payload.get("providers")
    response_providers: list[dict[str, Any]] = (
        [dict(item) for item in raw_providers]
        if isinstance(raw_providers, list)
        else []
    )
    retained_ids = {
        str(item.get("provider"))
        for item in response_providers
        if isinstance(item, dict) and item.get("provider")
    }
    if query.providers:
        unknown = [
            name
            for name in query.providers
            if name not in allowed and name not in retained_ids
        ]
        if unknown:
            valid = sorted(allowed | retained_ids)
            raise UsageStatsUsageError(
                "unknown provider(s): "
                + ", ".join(unknown)
                + ("; valid providers: " + ", ".join(valid) if valid else "")
            )

    eligible_set = set(eligible)
    history_only = sorted(
        {
            str(item.get("provider"))
            for item in response_providers
            if isinstance(item, dict)
            and item.get("provider")
            and str(item.get("provider")) not in eligible_set
        }
    )
    if query.providers:
        wanted = set(query.providers)
        scoped = [
            item for item in response_providers if str(item.get("provider")) in wanted
        ]
    elif query.include_disabled:
        scoped = list(response_providers)
    else:
        scoped = [
            item
            for item in response_providers
            if str(item.get("provider")) in eligible_set
        ]
        if not eligible_set:
            scoped = list(response_providers)

    if query.windows:
        wanted_windows = set(query.windows)
        for item in scoped:
            windows = item.get("windows")
            if isinstance(windows, list):
                item["windows"] = [
                    window
                    for window in windows
                    if isinstance(window, dict)
                    and str(window.get("key")) in wanted_windows
                ]

    coverage = payload.get("coverage")
    coverage_map: dict[str, Any] = dict(coverage) if isinstance(coverage, dict) else {}
    range_wire = payload.get("range")
    range_info: dict[str, Any] = (
        dict(range_wire) if isinstance(range_wire, dict) else {}
    )

    summary = summarize_usage_providers(scoped)
    summary["coverage_and_events"] = build_coverage_summary(coverage_map, scoped)

    disables: dict[str, dict[str, Any]] = {}
    for name, record in dict(disables_snapshot or {}).items():
        try:
            disables[str(name)] = {
                "provider": getattr(record, "provider", name),
                "mode": getattr(record, "mode", None),
                "expires_at": getattr(record, "expires_at", None),
                "source": getattr(record, "source", None),
            }
        except Exception:
            continue

    try:
        display_snapshot = load_project_display_snapshot()
    except Exception:
        from sase._project_display_snapshot import ProjectDisplaySnapshot

        display_snapshot = ProjectDisplaySnapshot()

    drilldown = query.drilldown_provider
    resolved_machine = machine or _local_machine_name(get_local_machine_name)
    local_activity: dict[str, Any] | None = None
    if drilldown:
        local_activity = _load_drilldown_local_activity(
            drilldown,
            query,
            current=current,
            display_snapshot=display_snapshot,
            machine=resolved_machine,
            range_info=range_info,
        )
    try:
        timezone_name = str(get_timezone())
    except Exception:
        timezone_name = "UTC"
    generated_at = datetime.fromtimestamp(current, tz=UTC).isoformat()
    view = UsageStatsView(
        query=query,
        providers=tuple(scoped),
        range_info=range_info,
        coverage=coverage_map,
        summary=summary,
        machine=resolved_machine,
        generated_at=generated_at,
        timezone=timezone_name,
        group_by=query.group_by,
        drilldown_provider=drilldown,
        local_activity=local_activity,
        disables=disables,
        eligible_providers=tuple(eligible),
        history_only_providers=tuple(history_only),
        warn_percent=float(settings.warn_percent),
        critical_percent=float(settings.critical_percent),
        display_snapshot=display_snapshot,
        data={
            "providers": [dict(item) for item in scoped],
            "range": dict(range_info),
            "coverage": dict(coverage_map),
            "summary": dict(summary),
            "group_by": query.group_by,
            "drilldown_provider": drilldown,
            "local_activity": dict(local_activity) if local_activity else None,
            "project_filter_applied": False,
        },
    )
    return view


def _local_machine_name(loader: Any) -> str:
    try:
        name = loader()
    except Exception:
        name = None
    if isinstance(name, str) and name:
        return name
    try:
        return socket.gethostname()
    except Exception:
        return "unknown"


def _load_drilldown_local_activity(
    provider_id: str,
    query: UsageStatsQuery,
    *,
    current: float,
    display_snapshot: Any,
    machine: str | None = None,
    range_info: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Load single-provider run correlation plus optional token totals."""
    from sase.stats.query import query_run_stats

    start_ts = int(query.range.start_ts)
    end_ts = int(query.range.end_ts)
    if start_ts <= 0 and isinstance(range_info, dict):
        try:
            effective_start = range_info.get("effective_start_ts")
            effective_end = range_info.get("effective_end_ts")
            if isinstance(effective_start, (int, float)) and isinstance(
                effective_end, (int, float)
            ):
                start_ts = int(effective_start)
                end_ts = int(effective_end)
        except Exception:
            pass
    try:
        run_payload = query_run_stats(
            start_ts=start_ts,
            end_ts=end_ts,
            runtime_group_by="agent",
            provider=provider_id,
        )
    except Exception:
        run_payload = {}
    projects: list[dict[str, Any]] = []
    try:
        work = run_payload.get("work") if isinstance(run_payload, dict) else None
        rows = work.get("projects") if isinstance(work, dict) else None
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                key = str(row.get("project") or row.get("key") or "")
                if not key:
                    continue
                try:
                    label = display_snapshot.label_for(key)
                except Exception:
                    label = key
                projects.append({**row, "key": key, "label": label})
    except Exception:
        projects = []
    tokens: dict[str, float] | None = _load_token_totals(
        provider_id,
        start_ts=start_ts,
        end_ts=end_ts,
    )
    totals: dict[str, Any] = {}
    try:
        raw_totals = (
            run_payload.get("totals") if isinstance(run_payload, dict) else None
        )
        if isinstance(raw_totals, dict):
            totals = dict(raw_totals)
    except Exception:
        totals = {}
    if isinstance(machine, str) and machine:
        machine_name = machine
    else:
        try:
            from sase.config import get_local_machine_name as _get_machine

            machine_name = _local_machine_name(_get_machine)
        except Exception:
            machine_name = "unknown"
    return {
        "provider": provider_id,
        "machine": machine_name,
        "correlation": True,
        "totals": totals,
        "projects": projects,
        "tokens": tokens,
    }


def _load_token_totals(
    provider_id: str,
    *,
    start_ts: int,
    end_ts: int,
) -> dict[str, float] | None:
    """Sum local telemetry token counters; return None when unavailable."""
    try:
        from sase.telemetry._config import get_telemetry_config
        from sase.telemetry.query import query_range
    except Exception:
        return None
    try:
        if not get_telemetry_config().enabled:
            return None
    except Exception:
        return None
    if end_ts <= start_ts:
        return None
    step_seconds = max(1, end_ts - start_ts)
    totals: dict[str, float] = {}
    try:
        for metric in _TOKEN_METRICS:
            try:
                payload = query_range(
                    metric,
                    start_ts=start_ts,
                    end_ts=end_ts,
                    step_seconds=step_seconds,
                    kind="counter",
                    aggregation="sum",
                    filters={"provider": provider_id},
                )
            except Exception:
                continue
            if not isinstance(payload, dict):
                continue
            series = payload.get("series")
            if not isinstance(series, list):
                continue
            total = 0.0
            seen = False
            for entry in series:
                if not isinstance(entry, dict):
                    continue
                points = entry.get("points")
                if not isinstance(points, list):
                    continue
                for point in points:
                    if not isinstance(point, dict):
                        continue
                    number = point.get("value")
                    if isinstance(number, bool):
                        continue
                    if isinstance(number, (int, float)):
                        total += float(number)
                        seen = True
            if seen:
                totals[metric] = total
    except Exception:
        return None
    return totals or None
