"""Weekly allowance example shared by CLI preview and alias routing tests."""

from typing import Any

from sase.core.rust import require_rust_binding
from sase.llm_provider.usage.store import ProviderUsageStoreRead

NOW = 1_800_000_000.0
_WEEK = 604_800
# Weekly percentages left and even-pace marks from the five-provider example.
READINGS = {
    "claude": (83, 88),
    "codex": (94, 87),
    "agy": (96, 55),
    "grok": (97, 58),
    "muse": (85, 7),
}


def usage_observations(
    readings: dict[str, tuple[int, int]], now: float = NOW
) -> list[dict[str, Any]]:
    return [
        {
            "schema_version": 1,
            "provider": name,
            "context_id": "test",
            "account_generation": 1,
            "ordering_token": now,
            "received_at": now,
            "source": "probe",
            "outcome": "ok",
            "completeness": "complete",
            "windows": [
                {
                    "key": "weekly",
                    "label": "Weekly",
                    "used_percent": 100 - left,
                    "applicability": {"kind": "account"},
                    "observed_at": now,
                    "resets_at": now + _WEEK * (even - 5) / 95,
                    "duration_seconds": _WEEK,
                    "source": "probe",
                    "vendor_state": "allowed",
                }
            ],
        }
        for name, (left, even) in readings.items()
    ]


def usage_read(readings: dict[str, tuple[int, int]]) -> ProviderUsageStoreRead:
    snapshot = require_rust_binding("provider_usage_project_snapshot")(
        usage_observations(readings), NOW
    )
    return ProviderUsageStoreRead(version=1, snapshot=snapshot, diagnostics=())
