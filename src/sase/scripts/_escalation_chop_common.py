"""Counters and incident timing shared by the escalation chop modules."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

SETTLEMENT_GRACE_SECONDS = 120.0


@dataclass
class Counts:
    projects: int = 0
    incidents: int = 0
    reconciled: int = 0
    reserved: int = 0
    examined: int = 0
    eligible: int = 0
    skipped: int = 0
    submission_attempts: int = 0
    submitted: int = 0
    failed: int = 0
    cancelled: int = 0
    forwarded: int = 0
    boundaries: int = 0
    deferred: int = 0
    errors: int = 0
    warnings: list[str] = field(default_factory=list)

    def fields(self) -> dict[str, int]:
        return {
            "projects": self.projects,
            "incidents": self.incidents,
            "reconciled": self.reconciled,
            "reserved": self.reserved,
            "examined": self.examined,
            "eligible": self.eligible,
            "skipped": self.skipped,
            "submission_attempts": self.submission_attempts,
            "submitted": self.submitted,
            "failed": self.failed,
            "cancelled": self.cancelled,
            "forwarded": self.forwarded,
            "boundaries": self.boundaries,
            "deferred": self.deferred,
            "errors": self.errors,
        }


def epoch(value: object) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def incident_anchor(incident: dict[str, Any]) -> float | None:
    return epoch(incident.get("updated_at") or incident.get("created_at"))
