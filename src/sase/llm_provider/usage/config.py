"""Parse subscription usage and pacing configuration."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from collections.abc import Mapping, Sequence
from typing import Any

from sase.config.core import current_config_token
from sase.core.rust import require_rust_binding
from sase.llm_provider.usage._wire import ProviderUsageIndicatorDiagnostic
from sase.llm_provider.usage.types import UsageSkipReason
from sase.llm_provider.usage._facade import provider_usage_validate_indicator_config

log = logging.getLogger(__name__)

DEFAULT_USAGE_ENABLED = True
DEFAULT_REFRESH_SECONDS = 300.0
MIN_REFRESH_SECONDS = 60.0
DEFAULT_ACTIVE_REFRESH_SECONDS = 120.0
MIN_ACTIVE_REFRESH_SECONDS = 60.0
DEFAULT_WARN_PERCENT = 75.0
DEFAULT_CRITICAL_PERCENT = 90.0
DEFAULT_USAGE_HISTORY_DAYS = 90

_indicator_settings_cache: tuple[tuple[Any, ...], UsageIndicatorSettings] | None = None
_indicator_diagnostics_token: tuple[Any, ...] | None = None


@dataclass(frozen=True)
class UsagePacingSettings:
    """Validated preferences grouped by rank and weekly reserve."""

    prefer: tuple[tuple[str, ...], ...]
    reserve_percent: float
    enabled: bool = False


def get_usage_pacing_settings(
    known_providers: Sequence[str] | None = None,
) -> UsagePacingSettings:
    """Normalize pacing settings or report the first invalid field."""
    from sase.llm_provider.config import get_llm_provider_config
    from sase.llm_provider.registry import registered_provider_names

    raw = get_llm_provider_config().get("pacing")
    if known_providers is None:
        known_providers = registered_provider_names()
    validate = require_rust_binding("provider_usage_validate_pacing_config")
    result = validate(raw, list(known_providers))
    if result["diagnostics"]:
        error = result["diagnostics"][0]
        raise ValueError(f"{error['path']}: {error['message']}")
    config = result["config"]
    return UsagePacingSettings(
        prefer=tuple(tuple(group) for group in config["prefer"]),
        reserve_percent=config["reserve_percent"],
        enabled=config["enabled"],
    )


@dataclass(frozen=True)
class UsageMetricsSettings:
    """Resolved machine-local usage collection preferences."""

    enabled: bool = DEFAULT_USAGE_ENABLED
    refresh_seconds: float = DEFAULT_REFRESH_SECONDS
    active_refresh_seconds: float = DEFAULT_ACTIVE_REFRESH_SECONDS
    warn_percent: float = DEFAULT_WARN_PERCENT
    critical_percent: float = DEFAULT_CRITICAL_PERCENT
    history_days: int = DEFAULT_USAGE_HISTORY_DAYS
    providers: Mapping[str, bool] = field(default_factory=dict)

    def provider_enabled(self, provider: str) -> bool:
        """Return whether *provider* is allowed to collect, given the global flag."""
        if not self.enabled:
            return False
        override = self.providers.get(provider)
        if override is None:
            return True
        return override


@dataclass(frozen=True)
class UsageIndicatorSettings:
    """Resolved display preferences for header usage-window indicators."""

    enabled: bool = True
    raw: object | None = None
    config: Mapping[str, Any] = field(default_factory=dict)
    diagnostics: tuple[ProviderUsageIndicatorDiagnostic, ...] = ()


def get_usage_metrics_settings() -> UsageMetricsSettings:
    """Load and validate ``llm_provider.usage_metrics``."""
    section = _load_usage_metrics_section()
    defaults = UsageMetricsSettings()
    enabled = _as_bool(section.get("enabled"), defaults.enabled)
    refresh_seconds = _as_number(
        section.get("refresh_seconds"), defaults.refresh_seconds
    )
    active_refresh_seconds = _as_number(
        section.get("active_refresh_seconds"), defaults.active_refresh_seconds
    )
    warn_percent = _as_number(section.get("warn_percent"), defaults.warn_percent)
    critical_percent = _as_number(
        section.get("critical_percent"), defaults.critical_percent
    )
    history_days = _as_history_days(section.get("history_days"), defaults.history_days)
    try:
        _validate_metrics(refresh_seconds, warn_percent, critical_percent)
    except (TypeError, ValueError, AttributeError) as exc:
        log.warning("ignoring invalid llm_provider.usage_metrics values: %s", exc)
        refresh_seconds = defaults.refresh_seconds
        warn_percent = defaults.warn_percent
        critical_percent = defaults.critical_percent
    active_refresh_seconds = _clamp_active_cadence(
        active_refresh_seconds, refresh_seconds, defaults.active_refresh_seconds
    )
    return UsageMetricsSettings(
        enabled=enabled,
        refresh_seconds=refresh_seconds,
        active_refresh_seconds=active_refresh_seconds,
        warn_percent=warn_percent,
        critical_percent=critical_percent,
        history_days=history_days,
        providers=_provider_overrides(section.get("providers")),
    )


def get_usage_indicator_settings() -> UsageIndicatorSettings:
    """Load and normalize ``llm_provider.usage_metrics.indicator`` settings."""
    global _indicator_settings_cache  # noqa: PLW0603

    token = current_config_token()
    cached = _indicator_settings_cache
    if cached is not None and cached[0] == token:
        return cached[1]
    section = _load_usage_metrics_section()
    raw = section.get("indicator")
    validation = provider_usage_validate_indicator_config(raw)
    enabled = validation.config.get("enabled", True)
    settings = UsageIndicatorSettings(
        enabled=enabled if isinstance(enabled, bool) else True,
        raw=raw,
        config=validation.config,
        diagnostics=validation.diagnostics,
    )
    _log_indicator_diagnostics_once(token, settings.diagnostics)
    _indicator_settings_cache = (token, settings)
    return settings


def collection_skip_reason(provider: str) -> UsageSkipReason | None:
    """Return why collection is inactive, or ``None`` when probes may run."""
    settings = get_usage_metrics_settings()
    if not settings.enabled:
        return "config_disabled"
    if not settings.provider_enabled(provider):
        return "provider_disabled"
    return None


def _log_indicator_diagnostics_once(
    token: tuple[Any, ...],
    diagnostics: tuple[ProviderUsageIndicatorDiagnostic, ...],
) -> None:
    global _indicator_diagnostics_token  # noqa: PLW0603

    if not diagnostics or _indicator_diagnostics_token == token:
        return
    details = "; ".join(
        f"{diagnostic.path}: {diagnostic.message}" for diagnostic in diagnostics
    )
    log.warning(
        "ignoring invalid llm_provider.usage_metrics.indicator values: %s", details
    )
    _indicator_diagnostics_token = token


def _load_usage_metrics_section() -> dict[str, Any]:
    from sase.llm_provider.config import get_llm_provider_config

    section = get_llm_provider_config().get("usage_metrics", {}) or {}
    if not isinstance(section, dict):
        return {}
    return section


def _provider_overrides(raw: object) -> dict[str, bool]:
    if not isinstance(raw, dict):
        return {}
    overrides: dict[str, bool] = {}
    for name, value in raw.items():
        if not isinstance(name, str) or not name:
            continue
        if isinstance(value, bool):
            overrides[name] = value
            continue
        if not isinstance(value, dict):
            continue
        if "enabled" not in value:
            continue
        enabled = value.get("enabled")
        if isinstance(enabled, bool):
            overrides[name] = enabled
    return overrides


def _validate_metrics(
    refresh_seconds: float, warn_percent: float, critical_percent: float
) -> None:
    project = require_rust_binding("provider_usage_project_snapshot")
    project([], time.time(), refresh_seconds, warn_percent, critical_percent)


def _clamp_active_cadence(
    active_refresh_seconds: float, refresh_seconds: float, default: float
) -> float:
    """Clamp the hot cadence to ``[60, refresh_seconds]``.

    Non-finite or below-minimum values fall back to *default* (which the
    core also enforces); anything above the idle cadence is capped at it so
    a hot provider never polls slower than an idle one.
    """
    try:
        active = float(active_refresh_seconds)
    except (TypeError, ValueError):
        active = default
    if (
        active != active
        or active in (float("inf"), float("-inf"))
        or active < MIN_ACTIVE_REFRESH_SECONDS
    ):
        active = default
    return min(active, float(refresh_seconds))


def _as_history_days(value: object, default: int) -> int:
    """Return non-negative integer history retention, falling back to default."""
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value if value >= 0 else default
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return default
        number = int(value)
        if float(number) != value or number < 0:
            return default
        return number
    return default


def _as_bool(value: object, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _as_number(value: object, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return default
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        return default
    return number
