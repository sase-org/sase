"""Build the Rust ``ProviderUsageStatsQueryRequestWire`` payload."""

from __future__ import annotations

from typing import Any

from sase.stats.usage.models import UsageStatsQuery


def build_usage_stats_request(
    query: UsageStatsQuery,
    *,
    history_days: int,
    cadence_seconds: float,
    warn_percent: float,
    critical_percent: float,
    provider_min_intervals: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Return the JSON-safe request dict sent to ``provider_usage_stats_query``."""
    request: dict[str, Any] = {
        "schema_version": 1,
        "start_ts": float(query.range.start_ts),
        "end_ts": float(query.range.end_ts),
        "cadence_seconds": float(cadence_seconds),
        "warn_percent": float(warn_percent),
        "critical_percent": float(critical_percent),
        "history_days": int(history_days),
    }
    if provider_min_intervals is not None:
        request["provider_min_intervals"] = dict(provider_min_intervals)
    if query.providers:
        request["providers"] = list(query.providers)
    if query.windows:
        request["windows"] = list(query.windows)
    return request
