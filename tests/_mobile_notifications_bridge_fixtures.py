"""Shared fixtures for mobile notification bridge tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sase.notifications.models import Notification

_FRESH_FIXTURE_BASE = datetime.now(UTC).replace(microsecond=0)


def notification_snapshot(rows: list[Notification]) -> SimpleNamespace:
    return SimpleNamespace(
        notifications=rows,
        counts=SimpleNamespace(priority=1, errors=0, rest=1, muted=0),
        expired_ids=["expired-row"],
    )


def notification(
    notification_id: str,
    timestamp: str,
    *,
    action: str | None = None,
    icon: str | None = None,
    read: bool = False,
    dismissed: bool = False,
    silent: bool = False,
    resurfaced_at: str | None = None,
    files: list[str] | None = None,
    action_data: dict[str, str] | None = None,
) -> Notification:
    return Notification(
        id=notification_id,
        timestamp=fresh_fixture_timestamp(timestamp),
        sender="plan" if action == "PlanApproval" else "user-workflow",
        icon=icon,
        notes=[f"note {notification_id}"],
        files=files or [],
        action=action,
        action_data=action_data or {},
        read=read,
        dismissed=dismissed,
        silent=silent,
        resurfaced_at=resurfaced_at,
    )


def fresh_fixture_timestamp(timestamp: str) -> str:
    if not timestamp.startswith("2026-05-06T"):
        return timestamp
    parsed = datetime.fromisoformat(timestamp)
    offset = timedelta(
        hours=parsed.hour,
        minutes=parsed.minute,
        seconds=parsed.second,
        microseconds=parsed.microsecond,
    )
    return (_FRESH_FIXTURE_BASE + offset).isoformat()
