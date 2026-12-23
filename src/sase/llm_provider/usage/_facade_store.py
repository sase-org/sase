"""Usage-store path, snapshot load, and observation recording bindings."""

from __future__ import annotations

import time
from collections.abc import Mapping
from pathlib import Path

from sase.core.paths import sase_home
from sase.core.rust import require_rust_binding
from sase.llm_provider.usage._wire import (
    ProviderUsageStoreRead,
    ProviderUsageStoreWriteOutcome,
)
from sase.llm_provider.usage.constants import (
    DEFAULT_USAGE_CADENCE_SECONDS,
    DEFAULT_USAGE_CRITICAL_PERCENT,
    DEFAULT_USAGE_WARN_PERCENT,
)


def provider_usage_state_path() -> Path:
    """Return the canonical usage-state path under ``sase_home``."""
    binding = require_rust_binding("provider_usage_state_path")
    return Path(str(binding(str(sase_home()))))


def load_provider_usage(
    *,
    now: float | None = None,
    cadence_seconds: float = DEFAULT_USAGE_CADENCE_SECONDS,
    warn_percent: float = DEFAULT_USAGE_WARN_PERCENT,
    critical_percent: float = DEFAULT_USAGE_CRITICAL_PERCENT,
    provider_min_intervals: Mapping[str, float] | None = None,
) -> ProviderUsageStoreRead:
    """Load the public usage snapshot without repairing or rewriting state.

    Per-provider freshness uses ``max(cadence, floor)``. When
    *provider_min_intervals* is None the current plugin floors are used; pass
    an explicit (possibly empty) mapping to override them, e.g. ``{}`` for
    legacy freshness.
    """
    current = time.time() if now is None else now
    if provider_min_intervals is None:
        try:
            from sase.llm_provider.usage._probe_meta import usage_probe_floors

            floors: dict[str, float] | None = usage_probe_floors()
        except Exception:
            floors = None
    else:
        floors = dict(provider_min_intervals)
    binding = require_rust_binding("provider_usage_load")
    return ProviderUsageStoreRead.from_wire(
        binding(
            str(sase_home()),
            current,
            cadence_seconds,
            warn_percent,
            critical_percent,
            floors,
        )
    )


def record_provider_usage_observation(
    observation: Mapping[str, object],
    *,
    now: float | None = None,
    history_retention_days: int | None = None,
) -> ProviderUsageStoreWriteOutcome:
    """Validate, merge, and persist one normalized provider observation.

    *history_retention_days* forwards to the Rust history writer: ``None``
    uses the core default, ``0`` disables history writes, and a positive
    value folds raw samples after that many days.
    """
    current = time.time() if now is None else now
    binding = require_rust_binding("provider_usage_record_observation")
    if history_retention_days is None:
        try:
            from sase.llm_provider.usage.config import get_usage_metrics_settings

            history_retention_days = get_usage_metrics_settings().history_days
        except Exception:
            history_retention_days = None
    if history_retention_days is None:
        return ProviderUsageStoreWriteOutcome.from_wire(
            binding(str(sase_home()), dict(observation), current)
        )
    try:
        return ProviderUsageStoreWriteOutcome.from_wire(
            binding(
                str(sase_home()),
                dict(observation),
                current,
                int(history_retention_days),
            )
        )
    except TypeError:
        # Pre-ratchet wheels accept only three positional arguments.
        return ProviderUsageStoreWriteOutcome.from_wire(
            binding(str(sase_home()), dict(observation), current)
        )
