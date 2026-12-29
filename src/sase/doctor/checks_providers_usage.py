"""Subscription usage cache checks for ``sase doctor``."""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from sase.diagnostics import DiagnosticCheck
from sase.doctor._providers_common import optional_str
from sase.install_remedy import reinstall_remedy
from sase.llm_provider.usage.config import get_usage_metrics_settings
from sase.llm_provider.usage.presentation import duration_label
from sase.llm_provider.usage.refresh import eligible_usage_providers
from sase.llm_provider.usage.store import (
    ProviderUsageStateError,
    load_provider_usage,
    provider_usage_state_path,
)

if TYPE_CHECKING:
    from sase.doctor.runner import DoctorContext


def check_llm_usage(context: DoctorContext) -> DiagnosticCheck:
    """Check cached subscription-usage state without provider calls."""
    settings = get_usage_metrics_settings()
    data: dict[str, Any] = {
        "critical_percent": settings.critical_percent,
        "enabled": settings.enabled,
        "provider_overrides": dict(settings.providers),
        "refresh_seconds": settings.refresh_seconds,
        "sase_home": str(context.sase_home),
        "warn_percent": settings.warn_percent,
    }
    try:
        data["state_path"] = str(provider_usage_state_path())
    except Exception as exc:  # noqa: BLE001 - stale bindings are reported below.
        data["state_path_error"] = str(exc)

    if not settings.enabled:
        return DiagnosticCheck(
            id="llm.usage",
            group="llm",
            status="SKIP",
            title="Subscription usage cache",
            summary="Subscription usage collection is disabled in llm_provider.usage_metrics.",
            next_steps=(
                "Set llm_provider.usage_metrics.enabled=true, then run "
                "`sase usage refresh`.",
            ),
            data=data,
        )

    details: list[str] = []
    try:
        data["eligible_providers"] = list(eligible_usage_providers())
    except Exception as exc:  # noqa: BLE001 - doctor should report, not crash.
        details.append(f"eligible provider scan failed: {exc}")

    try:
        read = load_provider_usage(
            cadence_seconds=settings.refresh_seconds,
            warn_percent=settings.warn_percent,
            critical_percent=settings.critical_percent,
        )
    except (ProviderUsageStateError, OSError, RuntimeError, AttributeError) as exc:
        return DiagnosticCheck(
            id="llm.usage",
            group="llm",
            status="ERROR",
            title="Subscription usage cache",
            summary="Subscription usage cache could not be read.",
            details=(*details, str(exc)),
            next_steps=(
                "Run `sase usage refresh`; if this is a stale binding, "
                f"{reinstall_remedy()}.",
            ),
            data=data,
        )

    snapshot = read.snapshot
    providers = [
        dict(item)
        for item in snapshot.get("providers", [])
        if isinstance(item, Mapping)
    ]
    data.update(
        {
            "collection_health": snapshot.get("collection_health"),
            "diagnostics": [
                {"provider": item.provider, "message": item.message}
                for item in read.diagnostics
            ],
            "provider_count": len(providers),
            "collector_health_counts": _usage_collector_health_counts(providers),
            "stale_provider_count": _usage_stale_provider_count(providers),
            "status_counts": _usage_status_counts(providers),
        }
    )
    details.extend(
        f"{item.provider or 'store'}: {item.message}" for item in read.diagnostics
    )
    clock = time.time()
    failing_collectors = _usage_collector_health_providers(
        providers, state="failing", now=clock
    )
    degraded_collectors = _usage_collector_health_providers(
        providers, state="degraded", now=clock
    )
    details.extend(degraded_collectors)
    problem_providers = _usage_problem_providers(providers)
    if not providers:
        return DiagnosticCheck(
            id="llm.usage",
            group="llm",
            status="WARN",
            title="Subscription usage cache",
            summary="No subscription usage observations are cached.",
            details=tuple(details),
            next_steps=("Run `sase usage refresh`.",),
            data=data,
        )
    if failing_collectors or problem_providers or read.diagnostics:
        return DiagnosticCheck(
            id="llm.usage",
            group="llm",
            status="WARN",
            title="Subscription usage cache",
            summary="Subscription usage cache has collection problems.",
            details=(*details, *failing_collectors, *problem_providers),
            next_steps=(
                "Run `sase usage refresh`; rerun provider login if a provider "
                "is unauthenticated.",
            ),
            data=data,
        )
    if data["stale_provider_count"]:
        return DiagnosticCheck(
            id="llm.usage",
            group="llm",
            status="WARN",
            title="Subscription usage cache",
            summary="Subscription usage observations are stale.",
            details=tuple(details),
            next_steps=("Run `sase usage refresh`.",),
            data=data,
        )
    return DiagnosticCheck(
        id="llm.usage",
        group="llm",
        status="OK",
        title="Subscription usage cache",
        summary="Subscription usage cache is readable.",
        details=tuple(details),
        data=data,
    )


def _usage_problem_providers(providers: Sequence[Mapping[str, Any]]) -> tuple[str, ...]:
    problems: list[str] = []
    for provider in providers:
        status = str(provider.get("collection_status") or "")
        if status not in {"error", "unauthenticated"}:
            continue
        name = provider.get("provider") or "unknown"
        diagnostic = optional_str(provider.get("diagnostic"))
        suffix = f": {diagnostic}" if diagnostic else ""
        problems.append(f"{name}: {status}{suffix}")
    return tuple(problems)


def _usage_collector_health_providers(
    providers: Sequence[Mapping[str, Any]],
    *,
    state: str,
    now: float,
) -> tuple[str, ...]:
    details: list[str] = []
    for provider in providers:
        health = provider.get("collector_health")
        if not isinstance(health, Mapping):
            continue
        if str(health.get("state") or "") != state:
            continue
        name = provider.get("provider") or "unknown"
        failures = _failure_count(health)
        last_success = _relative_timestamp_label(health.get("last_success_at"), now)
        diagnostic = optional_str(provider.get("diagnostic"))
        suffix = f": {_bounded_diagnostic(diagnostic)}" if diagnostic else ""
        details.append(
            f"{name}: collector {state} ({failures} consecutive failures, "
            f"last success {last_success}){suffix}"
        )
    return tuple(details)


def _usage_stale_provider_count(providers: Sequence[Mapping[str, Any]]) -> int:
    count = 0
    for provider in providers:
        summary = provider.get("summary")
        if isinstance(summary, Mapping) and summary.get("freshness") == "stale":
            count += 1
            continue
        windows = provider.get("windows")
        if isinstance(windows, list) and any(
            isinstance(window, Mapping) and window.get("freshness") == "stale"
            for window in windows
        ):
            count += 1
    return count


def _usage_collector_health_counts(
    providers: Sequence[Mapping[str, Any]],
) -> dict[str, int]:
    counts: dict[str, int] = {}
    for provider in providers:
        health = provider.get("collector_health")
        state = (
            str(health.get("state") or "unknown")
            if isinstance(health, Mapping)
            else "unknown"
        )
        counts[state] = counts.get(state, 0) + 1
    return counts


def _usage_status_counts(providers: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for provider in providers:
        status = str(provider.get("collection_status") or "unknown")
        counts[status] = counts.get(status, 0) + 1
    return counts


def _relative_timestamp_label(value: Any, now: float) -> str:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return "never"
    timestamp = float(value)
    return f"{duration_label(max(now - timestamp, 0.0))} ago"


def _failure_count(health: Mapping[str, Any]) -> int:
    value = health.get("consecutive_failures")
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0
    return max(int(value), 0)


def _bounded_diagnostic(value: str, limit: int = 160) -> str:
    if len(value) <= limit:
        return value
    return value[: limit - 3].rstrip() + "..."
