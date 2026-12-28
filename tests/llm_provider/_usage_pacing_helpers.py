"""Weekly allowance example shared by CLI preview and alias routing tests."""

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


def usage_read(readings: dict[str, tuple[int, int]]) -> ProviderUsageStoreRead:
    observations = [
        {
            "schema_version": 1,
            "provider": name,
            "context_id": "test",
            "account_generation": 1,
            "ordering_token": NOW,
            "received_at": NOW,
            "source": "probe",
            "outcome": "ok",
            "completeness": "complete",
            "windows": [
                {
                    "key": "weekly",
                    "label": "Weekly",
                    "used_percent": 100 - left,
                    "applicability": {"kind": "account"},
                    "observed_at": NOW,
                    "resets_at": NOW + _WEEK * (even - 5) / 95,
                    "duration_seconds": _WEEK,
                    "source": "probe",
                    "vendor_state": "allowed",
                }
            ],
        }
        for name, (left, even) in readings.items()
    ]
    snapshot = require_rust_binding("provider_usage_project_snapshot")(
        observations, NOW
    )
    return ProviderUsageStoreRead(version=1, snapshot=snapshot, diagnostics=())
