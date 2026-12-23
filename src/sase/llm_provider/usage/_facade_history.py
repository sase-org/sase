"""Usage-history stats query and pruning bindings."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

from sase.core.paths import sase_home
from sase.core.rust import require_rust_binding
from sase.llm_provider.usage.errors import ProviderUsageStateError


def provider_usage_stats_wire_schema_version() -> int:
    """Return the Rust usage-stats query wire schema version."""
    binding = require_rust_binding("provider_usage_stats_wire_schema_version")
    return int(binding())


def query_provider_usage_stats(
    request: Mapping[str, object],
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Run the read-only usage-stats reducer without creating any files.

    The request follows the Rust ``ProviderUsageStatsQueryRequestWire`` shape
    (``start_ts``/``end_ts`` plus optional thresholds, filters, and
    ``history_days``). Callers that omit ``now`` let the core clock the query.
    """
    payload = dict(request)
    if now is not None:
        payload["now"] = float(now)
    binding = require_rust_binding("provider_usage_stats_query")
    result = binding(str(sase_home()), payload)
    if not isinstance(result, dict):
        raise ProviderUsageStateError("usage stats payload is not an object")
    return result


def prune_provider_usage_history(
    retention_days: int | None = None,
    *,
    now: float | None = None,
) -> None:
    """Fold raw history older than *retention_days* into hourly rollups.

    ``None`` resolves to the configured ``history_days`` default. Missing
    history files are a no-op in the core.
    """
    if retention_days is None:
        try:
            from sase.llm_provider.usage.config import get_usage_metrics_settings

            retention_days = get_usage_metrics_settings().history_days
        except Exception:
            from sase.llm_provider.usage.config import DEFAULT_USAGE_HISTORY_DAYS

            retention_days = DEFAULT_USAGE_HISTORY_DAYS
    current = time.time() if now is None else now
    binding = require_rust_binding("provider_usage_history_prune")
    binding(str(sase_home()), int(retention_days), float(current))
