"""Durable standing-alert store and shared standing models.

Split from :mod:`sase.agents_sync.publication_standing`; this module owns
the JSON store plus the shared dataclasses and helpers that the
observation and notification components both consume.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.agents_sync.io import atomic_write_json
from sase.core.agent_publication_standing import (
    STANDING_KINDS,
    StandingAlert,
)
from sase.core.paths import sase_home
from sase.notification_gates.durability import file_lock

log = logging.getLogger(__name__)

STANDING_ALERTS_FILENAME = "standing_alerts.json"
STANDING_ALERTS_SCHEMA_VERSION = 1
MAX_STANDING_DETAIL_CHARS = 500
STANDING_NOTIFICATION_SENDER = "agent-publication"

_logged_store_failures: set[str] = set()


def log_store_failure_once(key: str, message: str) -> None:
    """Log one store failure per process to keep persistence trouble visible."""

    if key in _logged_store_failures:
        return
    _logged_store_failures.add(key)
    log.warning("%s", message)


def _standing_alerts_path() -> Path:
    """Return the machine-wide standing-alert store path without touching disk."""

    return sase_home() / "agent_publication" / STANDING_ALERTS_FILENAME


def standing_alert_key(project: str, signature: str) -> tuple[str, str]:
    """Return the ``(project, signature)`` key for the standing store."""

    return (project, signature)


@dataclass(frozen=True)
class StandingReport:
    """One tick's outcome for a single observation or clear.

    Reported transitions (opened, changed, escalated) publish a standing
    alert. Only classification and decider fallbacks count as errors; cleared
    only fires the quiet +1 note.
    """

    transition: str
    failure_kind: str
    detail: str
    attempts: int
    alert: StandingAlert | StoredStandingAlert | None


@dataclass
class StoredStandingAlert:
    """One durable standing alert row, mirroring the Rust alert wire."""

    project: str
    signature: str
    failure_kind: str
    error_class: str
    detail: str
    attempts: int
    first_seen: float
    last_seen: float
    last_reported: float
    escalated: bool
    next_attempt_at: float
    project_scoped: bool
    opened: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "project": self.project,
            "signature": self.signature,
            "failure_kind": self.failure_kind,
            "error_class": self.error_class,
            "detail": self.detail,
            "attempts": self.attempts,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "last_reported": self.last_reported,
            "escalated": self.escalated,
            "next_attempt_at": self.next_attempt_at,
            "project_scoped": self.project_scoped,
            "opened": self.opened,
        }


def _parse_stored(raw: Any) -> StoredStandingAlert | None:
    if not isinstance(raw, dict):
        return None
    text_fields = ("project", "signature", "failure_kind")
    if any(not isinstance(raw.get(key), str) for key in text_fields):
        return None
    if raw["failure_kind"] not in STANDING_KINDS:
        return None
    numeric_fields = ("first_seen", "last_seen", "last_reported", "next_attempt_at")
    if any(not isinstance(raw.get(key), (int, float)) for key in numeric_fields):
        return None
    attempts = raw.get("attempts")
    if not isinstance(attempts, int) or isinstance(attempts, bool):
        return None
    if not isinstance(raw.get("escalated"), bool):
        return None
    if not isinstance(raw.get("project_scoped"), bool):
        return None
    opened = raw.get("opened", True)
    if not isinstance(opened, bool):
        return None
    error_class = raw.get("error_class", "")
    detail = raw.get("detail", "")
    if not isinstance(error_class, str) or not isinstance(detail, str):
        return None
    return StoredStandingAlert(
        project=raw["project"],
        signature=raw["signature"],
        failure_kind=raw["failure_kind"],
        error_class=error_class,
        detail=detail,
        attempts=attempts,
        first_seen=float(raw["first_seen"]),
        last_seen=float(raw["last_seen"]),
        last_reported=float(raw["last_reported"]),
        escalated=bool(raw["escalated"]),
        next_attempt_at=float(raw["next_attempt_at"]),
        project_scoped=bool(raw["project_scoped"]),
        opened=opened,
    )


def load_standing_alerts() -> dict[tuple[str, str], StoredStandingAlert]:
    """Load stored alerts, failing open to ``{}`` on any store trouble.

    A corrupt or unreadable store is quarantined aside (``*.corrupt-<ts>``)
    and logged once per process, so persistence trouble never hides a
    failing project behind an empty alert set.
    """

    path = _standing_alerts_path()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        _quarantine_corrupt_store(path, f"unreadable: {exc}")
        return {}
    if not isinstance(payload, dict):
        _quarantine_corrupt_store(path, "payload is not an object")
        return {}
    if payload.get("schema_version") != STANDING_ALERTS_SCHEMA_VERSION:
        _quarantine_corrupt_store(
            path, f"unsupported schema_version {payload.get('schema_version')!r}"
        )
        return {}
    raw_alerts = payload.get("alerts")
    if not isinstance(raw_alerts, dict):
        _quarantine_corrupt_store(path, "alerts is not an object")
        return {}
    alerts: dict[tuple[str, str], StoredStandingAlert] = {}
    for key, raw in raw_alerts.items():
        stored = _parse_stored(raw)
        parts = key.split("\x00")
        if (
            stored is None
            or len(parts) != 2
            or (stored.project, stored.signature) != (parts[0], parts[1])
        ):
            _quarantine_corrupt_store(path, f"invalid alert entry {key!r}")
            return {}
        alerts[standing_alert_key(stored.project, stored.signature)] = stored
    return alerts


def _quarantine_corrupt_store(path: Path, reason: str) -> None:
    log_store_failure_once(
        "corrupt",
        f"publication standing store {path} {reason}; failing open to no alerts",
    )
    try:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
        path.rename(path.with_name(f"{path.name}.corrupt-{stamp}"))
    except OSError as exc:
        log_store_failure_once(
            "quarantine",
            f"could not quarantine corrupt standing store {path}: {exc}",
        )


def save_standing_alerts(
    alerts: Mapping[tuple[str, str], StoredStandingAlert],
) -> bool:
    """Persist alerts under the store lock; fail open with ``False`` on error."""

    path = _standing_alerts_path()
    payload = {
        "schema_version": STANDING_ALERTS_SCHEMA_VERSION,
        "alerts": {
            f"{alert.project}\x00{alert.signature}": alert.to_dict()
            for alert in alerts.values()
        },
    }
    try:
        with file_lock(path.with_suffix(path.suffix + ".lock")):
            atomic_write_json(path, payload)
    except Exception as exc:  # noqa: BLE001 - persistence trouble fails open.
        log_store_failure_once(
            "save", f"could not save publication standing store {path}: {exc}"
        )
        return False
    return True


__all__ = [
    "MAX_STANDING_DETAIL_CHARS",
    "STANDING_ALERTS_FILENAME",
    "STANDING_ALERTS_SCHEMA_VERSION",
    "STANDING_NOTIFICATION_SENDER",
    "StandingReport",
    "StoredStandingAlert",
    "load_standing_alerts",
    "log_store_failure_once",
    "save_standing_alerts",
    "standing_alert_key",
]
