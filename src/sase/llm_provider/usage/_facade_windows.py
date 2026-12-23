"""Usage-indicator projection and usage-window policy bindings."""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from typing import Any

from sase.core.rust import require_rust_binding
from sase.llm_provider.provider_disable import is_finite_number
from sase.llm_provider.usage._wire import (
    ProviderUsageIndicatorConfigValidation,
    ProviderUsageIndicatorProjection,
)
from sase.llm_provider.usage.constants import (
    DEFAULT_USAGE_CADENCE_SECONDS,
    DEFAULT_USAGE_CRITICAL_PERCENT,
    DEFAULT_USAGE_WARN_PERCENT,
    PROVIDER_USAGE_INDICATOR_SCHEMA_VERSION,
)
from sase.llm_provider.usage.errors import ProviderUsageStateError


def provider_usage_indicator_schema_version() -> int:
    """Return the Rust usage-indicator projection schema version."""
    binding = require_rust_binding("provider_usage_indicator_schema_version")
    return int(binding())


def provider_usage_validate_indicator_config(
    indicator: object | None = None,
) -> ProviderUsageIndicatorConfigValidation:
    """Validate and normalize ``llm_provider.usage_metrics.indicator``."""
    binding = require_rust_binding("provider_usage_validate_indicator_config")
    return ProviderUsageIndicatorConfigValidation.from_wire(binding(indicator))


def provider_usage_project_indicator(
    snapshot: Mapping[str, object],
    *,
    indicator: object | None = None,
    eligible_providers: Sequence[str] | set[str] | frozenset[str] | None = None,
    now: float | None = None,
    cadence_seconds: float = DEFAULT_USAGE_CADENCE_SECONDS,
    warn_percent: float = DEFAULT_USAGE_WARN_PERCENT,
    critical_percent: float = DEFAULT_USAGE_CRITICAL_PERCENT,
    provider_min_intervals: Mapping[str, float] | None = None,
) -> ProviderUsageIndicatorProjection:
    """Return selected usage-window records from one public snapshot.

    Per-provider freshness uses ``max(cadence_seconds, floor)`` for providers
    named in *provider_min_intervals*; other providers use *cadence_seconds*
    as before. The key is sent to the Rust projection only when provided, so
    callers that pass nothing project exactly as today.
    """
    current = time.time() if now is None else now
    if not isinstance(snapshot, Mapping):
        raise ProviderUsageStateError("provider-usage snapshot is not an object")
    if not is_finite_number(current):
        raise ValueError("now must be finite")
    if eligible_providers is None:
        eligible = None
    else:
        eligible = sorted(dict.fromkeys(str(item) for item in eligible_providers))
    request: dict[str, object] = {
        "schema_version": PROVIDER_USAGE_INDICATOR_SCHEMA_VERSION,
        "snapshot": _indicator_snapshot_wire(snapshot),
        "indicator": indicator,
        "eligible_providers": eligible,
        "now": float(current),
        "cadence_seconds": float(cadence_seconds),
        "warn_percent": float(warn_percent),
        "critical_percent": float(critical_percent),
    }
    if provider_min_intervals is not None:
        request["provider_min_intervals"] = dict(provider_min_intervals)
    binding = require_rust_binding("provider_usage_project_indicator")
    return ProviderUsageIndicatorProjection.from_wire(binding(request))


def _indicator_snapshot_wire(snapshot: Mapping[str, object]) -> dict[str, object]:
    wire = dict(snapshot)
    raw_providers = wire.get("providers")
    if not isinstance(raw_providers, list):
        return wire
    providers: list[object] = []
    changed = False
    for provider in raw_providers:
        if not isinstance(provider, Mapping):
            providers.append(provider)
            continue
        if isinstance(provider.get("attention"), Mapping):
            providers.append(provider)
            continue
        provider_wire = dict(provider)
        provider_name = provider_wire.get("provider")
        provider_wire["attention"] = {
            "kind": "none",
            "provider": provider_name if isinstance(provider_name, str) else "",
            "window_key": None,
        }
        providers.append(provider_wire)
        changed = True
    if changed:
        wire["providers"] = providers
    return wire


def provider_usage_remaining_percent(used_percent: float) -> float:
    """Return the remaining percentage using the Rust domain policy."""
    if not is_finite_number(used_percent):
        raise ValueError("used_percent must be finite")
    binding = require_rust_binding("provider_usage_remaining_percent")
    return float(binding(float(used_percent)))


def provider_usage_format_remaining_text(used_percent: float) -> str:
    """Return user-facing remaining text using the Rust domain policy."""
    if not is_finite_number(used_percent):
        raise ValueError("used_percent must be finite")
    binding = require_rust_binding("provider_usage_format_remaining_text")
    return str(binding(float(used_percent)))


def provider_usage_window_applies(
    applicability: Mapping[str, object],
    model_id: str | None = None,
) -> str:
    """Return whether a window applies to *model_id*.

    The Rust binding reports ``applies``, ``does_not_apply``, or ``unknown``.
    """
    binding = require_rust_binding("provider_usage_window_applies")
    return str(binding(dict(applicability), model_id))


def provider_usage_summarize_for_model(
    windows: Sequence[Mapping[str, object]],
    model_id: str,
) -> dict[str, Any] | None:
    """Return the tightest applicable public-window summary for *model_id*."""
    binding = require_rust_binding("provider_usage_summarize_for_model")
    result = binding([dict(window) for window in windows], model_id)
    if result is None:
        return None
    if not isinstance(result, dict):
        raise ProviderUsageStateError("usage summary is not an object")
    return result
