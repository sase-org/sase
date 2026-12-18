"""Project Rust usage-stats wires into KPI summaries.

Every helper reads one window at a time and never merges percentages across
distinct window keys (``glossary:usage-window``).
"""

from __future__ import annotations

from typing import Any


def _iter_windows(
    providers: list[dict[str, Any]],
) -> Any:
    for provider in providers:
        provider_id = str(provider.get("provider", ""))
        for window in provider.get("windows") or []:
            if isinstance(window, dict):
                yield provider_id, window


def _as_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if number != number or number in (float("inf"), float("-inf")):
            return None
        return number
    return None


def summarize_usage_providers(
    providers: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute cross-provider KPI pointers without merging window percentages."""
    tightest_now: dict[str, Any] | None = None
    lowest_in_range: dict[str, Any] | None = None
    fastest_burn: dict[str, Any] | None = None
    cap_hits = 0
    anomalies = 0
    resets = 0
    for provider_id, window in _iter_windows(providers):
        key = str(window.get("key", ""))
        current = (
            window.get("current") if isinstance(window.get("current"), dict) else None
        )
        stats = (
            window.get("range_stats")
            if isinstance(window.get("range_stats"), dict)
            else {}
        )
        if current is not None:
            remaining = _as_float(current.get("remaining_percent"))
            if remaining is not None and (
                tightest_now is None or remaining < tightest_now["remaining_percent"]
            ):
                tightest_now = {
                    "provider": provider_id,
                    "window_key": key,
                    "remaining_percent": remaining,
                    "used_percent": _as_float(current.get("used_percent")),
                }
        low_remaining = _as_float(stats.get("low_remaining_percent"))
        if low_remaining is not None and (
            lowest_in_range is None
            or low_remaining < lowest_in_range["low_remaining_percent"]
        ):
            lowest_in_range = {
                "provider": provider_id,
                "window_key": key,
                "low_remaining_percent": low_remaining,
                "low_observed_at": stats.get("low_observed_at"),
                "peak_used_percent": _as_float(stats.get("peak_used_percent")),
            }
        burned = _as_float(stats.get("burned_pp")) or 0.0
        if fastest_burn is None or burned > fastest_burn["burned_pp"]:
            fastest_burn = {
                "provider": provider_id,
                "window_key": key,
                "burned_pp": burned,
                "window_equivalents": _as_float(stats.get("window_equivalents")) or 0.0,
            }
        cap_hits += int(stats.get("cap_hit_count") or 0)
        anomalies += int(stats.get("anomaly_count") or 0)
        resets += int(stats.get("reset_count") or 0)
    return {
        "tightest_now": tightest_now,
        "lowest_in_range": lowest_in_range,
        "fastest_burn": fastest_burn,
        "event_counts": {
            "cap_hits": cap_hits,
            "anomalies": anomalies,
            "resets": resets,
        },
    }


def build_coverage_summary(
    coverage: dict[str, Any],
    providers: list[dict[str, Any]],
) -> dict[str, Any]:
    """Summarize store coverage and cold-start state for banners."""
    event_total = 0
    for provider in providers:
        events = provider.get("events")
        if isinstance(events, list):
            event_total += len(events)
        for window in provider.get("windows") or []:
            if isinstance(window, dict) and isinstance(window.get("events"), list):
                event_total += len(window["events"])
    return {
        "store_exists": bool(coverage.get("store_exists", False)),
        "history_days": coverage.get("history_days"),
        "history_started_ts": coverage.get("history_started_ts"),
        "selected_earliest_sample_ts": coverage.get("selected_earliest_sample_ts"),
        "truncated_before_ts": coverage.get("truncated_before_ts"),
        "raw_cutoff_ts": coverage.get("raw_cutoff_ts"),
        "last_compacted_ts": coverage.get("last_compacted_ts"),
        "storage_epoch": coverage.get("storage_epoch"),
        "cold_start": not bool(coverage.get("store_exists", False)),
        "event_count": event_total,
        "diagnostics": list(coverage.get("diagnostics") or []),
    }
