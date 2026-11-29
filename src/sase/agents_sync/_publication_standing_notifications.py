"""One-per-alert standing notifications.

Split from :mod:`sase.agents_sync.publication_standing`; this module fires
the single notification per reported transition and settles cleared rows.
"""

from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import logging
import time
from uuid import uuid4

from sase.core.agent_publication_standing import (
    STANDING_TRANSITION_CHANGED,
    STANDING_TRANSITION_CLEARED,
    STANDING_TRANSITION_ESCALATED,
    STANDING_TRANSITION_OPENED,
    StandingAlert,
)
from sase.agents_sync._publication_standing_store import (
    STANDING_NOTIFICATION_SENDER,
    StandingReport,
    StoredStandingAlert,
)

log = logging.getLogger(__name__)


def _standing_dedup_key(project: str, signature: str) -> str:
    """Return the per-alert notification dedup key."""

    digest = hashlib.sha256(signature.encode("utf-8")).hexdigest()[:16]
    return f"agent-publication-standing:{project}:{digest}"


def report_standing_transition(
    report: StandingReport,
    *,
    now: float | None = None,
) -> None:
    """Fire the one notification for a reported transition.

    Unchanged ticks never reach this function, so the notification store is
    rewritten only on transitions. Fallback reports carry no alert and never
    touch notifications; the caller counts them directly. Notification
    trouble is logged and never retries the drain.
    """

    if report.alert is None or report.transition not in (
        STANDING_TRANSITION_OPENED,
        STANDING_TRANSITION_CHANGED,
        STANDING_TRANSITION_ESCALATED,
        STANDING_TRANSITION_CLEARED,
    ):
        return
    project = report.alert.project
    observed = now if now is not None else time.time()
    timestamp = datetime.fromtimestamp(observed, tz=UTC).isoformat()
    try:
        if report.transition == STANDING_TRANSITION_CLEARED:
            _append_cleared_plus_one(project, report.alert, timestamp)
        elif report.transition == STANDING_TRANSITION_ESCALATED:
            _append_escalated_plus_one(project, report.alert, timestamp)
        else:
            _upsert_alert_notification(
                project, report.alert, report.transition, timestamp
            )
    except Exception as exc:  # noqa: BLE001 - notification failure retries nothing.
        log.warning(
            "Could not store publication standing notification for %s: %s",
            project,
            exc,
        )


def _alert_notes(
    project: str, alert: StoredStandingAlert | StandingAlert, transition: str
) -> list[str]:
    attempts = getattr(alert, "attempts", 0)
    detail = getattr(alert, "detail", "")
    lines = [
        f"Agent publication {transition} for {project}: "
        f"{alert.failure_kind} (attempt {attempts})",
    ]
    if detail:
        lines.append(detail)
    return lines


def _upsert_alert_notification(
    project: str,
    alert: StoredStandingAlert | StandingAlert,
    transition: str,
    timestamp: str,
) -> None:
    from sase.notifications.models import Notification, normalize_notification_tags
    from sase.notifications.store import upsert_notification

    dedup_key = _standing_dedup_key(project, alert.signature)
    notification = Notification(
        id=str(uuid4()),
        timestamp=timestamp,
        sender=STANDING_NOTIFICATION_SENDER,
        icon="!",
        color="#D14343",
        notes=_alert_notes(project, alert, transition),
        tags=normalize_notification_tags(["agents-sync", "publication", "error"]),
        dedup_key=dedup_key,
    )
    # A dedup key requires a +1 note for the on-match branch; on the create
    # branch the row is minted from the notification above.
    if transition == STANDING_TRANSITION_CHANGED:
        note = (
            f"changed: {alert.failure_kind} (attempt {getattr(alert, 'attempts', 0)})"
        )
    else:
        note = (
            f"still failing: {alert.failure_kind} "
            f"(attempt {getattr(alert, 'attempts', 0)})"
        )
    upsert_notification(
        notification,
        plus_one_note=note,
        plus_one_timestamp=timestamp,
    )


def _append_escalated_plus_one(
    project: str, alert: StoredStandingAlert | StandingAlert, timestamp: str
) -> None:
    from sase.notifications.store import append_notification_plus_one

    outcome = append_notification_plus_one(
        note=f"escalated after 24h: {alert.failure_kind} "
        f"(attempt {getattr(alert, 'attempts', 0)})",
        sender=STANDING_NOTIFICATION_SENDER,
        timestamp=timestamp,
        dedup_key=_standing_dedup_key(project, alert.signature),
    )
    if getattr(outcome, "action", None) == "no_match":
        _upsert_alert_notification(
            project, alert, STANDING_TRANSITION_ESCALATED, timestamp
        )


def _append_cleared_plus_one(
    project: str, alert: StoredStandingAlert | StandingAlert, timestamp: str
) -> None:
    from sase.notifications.store import append_notification_plus_one

    # Cleared updates the row without creating a new unread row; when the row
    # is already gone there is nothing to update.
    dedup_key = _standing_dedup_key(project, alert.signature)
    failure: Exception | None = None
    try:
        append_notification_plus_one(
            note=f"cleared at {timestamp}",
            sender=STANDING_NOTIFICATION_SENDER,
            timestamp=timestamp,
            dedup_key=dedup_key,
        )
    except Exception as exc:  # noqa: BLE001 - settling fails open.
        failure = exc
    try:
        from sase.notifications.store import load_notifications, mark_many_dismissed

        ids = [
            row.id
            for row in load_notifications()
            if row.sender == STANDING_NOTIFICATION_SENDER and row.dedup_key == dedup_key
        ]
        if ids:
            mark_many_dismissed(ids)
    except Exception as exc:  # noqa: BLE001 - notification trouble fails open.
        failure = failure or exc
    if failure is not None:
        log.warning(
            "Could not fully settle cleared publication standing notification for %s: %s",
            project,
            failure,
        )


__all__ = [
    "report_standing_transition",
]
