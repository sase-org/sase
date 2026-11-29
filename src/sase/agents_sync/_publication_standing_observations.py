"""Tick observations, backoff gating, and standing queries.

Split from :mod:`sase.agents_sync.publication_standing`; this module folds
one tick's observations into the durable store owned by
:mod:`sase.agents_sync._publication_standing_store`.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from typing import Any

from sase.core.agent_publication_standing import (
    STANDING_KINDS,
    STANDING_TRANSITION_CHANGED,
    STANDING_TRANSITION_CLEARED,
    STANDING_TRANSITION_ESCALATED,
    STANDING_TRANSITION_NONE,
    STANDING_TRANSITION_OPENED,
    StandingAlert,
    StandingDecision,
    decide_publication_standing,
)
from sase.agents_sync._publication_standing_store import (
    MAX_STANDING_DETAIL_CHARS,
    StandingReport,
    StoredStandingAlert,
    log_store_failure_once,
    standing_alert_key,
)

log = logging.getLogger(__name__)

_REPORTED_TRANSITIONS = frozenset(
    {
        STANDING_TRANSITION_OPENED,
        STANDING_TRANSITION_CHANGED,
        STANDING_TRANSITION_ESCALATED,
    }
)


def _stored_from_decided(alert: StandingAlert) -> StoredStandingAlert:
    return StoredStandingAlert(
        project=alert.project,
        signature=alert.signature,
        failure_kind=alert.failure_kind,
        error_class=alert.error_class,
        detail=alert.detail,
        attempts=alert.attempts,
        first_seen=alert.first_seen,
        last_seen=alert.last_seen,
        last_reported=alert.last_reported,
        escalated=alert.escalated,
        next_attempt_at=alert.next_attempt_at,
        project_scoped=alert.project_scoped,
        opened=alert.opened,
    )


def _stored_to_previous(stored: StoredStandingAlert) -> dict[str, Any]:
    return {
        "project": stored.project,
        "signature": stored.signature,
        "failure_kind": stored.failure_kind,
        "error_class": stored.error_class,
        "detail": stored.detail,
        "attempts": stored.attempts,
        "first_seen": stored.first_seen,
        "last_seen": stored.last_seen,
        "last_reported": stored.last_reported,
        "escalated": stored.escalated,
        "next_attempt_at": stored.next_attempt_at,
        "project_scoped": stored.project_scoped,
        "opened": stored.opened,
    }


def _build_observation(
    project: str,
    failure_kind: str,
    detail: str,
) -> dict[str, Any] | None:
    """Build one standing observation, or ``None`` when classification fails.

    The signature comes from the error-groups normalizer so volatile tokens
    never split one cause; the class comes from Rust publication error
    classification. A ``None`` return keeps the tick on today's counting so
    classifier trouble fails open to visible errors.
    """

    if failure_kind not in STANDING_KINDS:
        log_store_failure_once(
            f"kind:{failure_kind}",
            f"unknown publication standing failure kind {failure_kind!r}",
        )
        return None
    try:
        from sase.core.axe_error_facade import normalize_error_signature
        from sase.core.agent_publication_recovery_publication import (
            classify_publication_error,
        )

        text = detail.strip() or failure_kind
        signature = normalize_error_signature(text)
        error_class = classify_publication_error(text)
    except Exception as exc:  # noqa: BLE001 - fail open to today's counting.
        log_store_failure_once(
            "classify",
            f"could not classify publication failure for standing: {exc}",
        )
        return None
    if not signature:
        return None
    return {
        "project": project,
        "signature": signature,
        "failure_kind": failure_kind,
        "error_class": error_class,
        "detail": text[:MAX_STANDING_DETAIL_CHARS],
    }


def apply_project_observations(
    alerts: dict[tuple[str, str], StoredStandingAlert],
    project: str,
    observations: list[tuple[str, str]],
    *,
    now: float | None = None,
    clean: bool = False,
) -> list[StandingReport]:
    """Fold one tick's observations into the store.

    Each ``(failure_kind, detail)`` observation becomes or updates the
    ``(project, signature)`` alert for its normalized signature. Reported
    transitions (opened, changed, escalated) and observations that fail to
    classify (counted directly, exactly like today) are returned; unchanged
    ticks update attempt counts silently. When *clean* is true and no
    observation was recorded, open alerts for *project* transition to
    cleared (returned with their last stored row for the quiet +1 note).
    Alerts for *project* with no matching observation also clear once at
    least one observation classified, so a signature change clears the old
    alert while opening the new one.
    """

    observed = now if now is not None else time.time()
    reported: list[StandingReport] = []
    seen: set[tuple[str, str]] = set()
    for failure_kind, detail in observations:
        observation = _build_observation(project, failure_kind, detail)
        if observation is None:
            reported.append(
                StandingReport(
                    transition=STANDING_TRANSITION_NONE,
                    failure_kind=failure_kind,
                    detail=detail,
                    attempts=0,
                    alert=None,
                )
            )
            continue
        key = standing_alert_key(project, observation["signature"])
        seen.add(key)
        previous = alerts.get(key)
        try:
            decision: StandingDecision = decide_publication_standing(
                _stored_to_previous(previous) if previous is not None else None,
                observation,
                now=observed,
            )
        except Exception as exc:  # noqa: BLE001 - fail open to today's counting.
            log_store_failure_once(
                "decide", f"publication standing decider failed for {project}: {exc}"
            )
            reported.append(
                StandingReport(
                    transition=STANDING_TRANSITION_NONE,
                    failure_kind=failure_kind,
                    detail=detail,
                    attempts=0,
                    alert=None,
                )
            )
            continue
        if decision.alert is not None:
            alerts[key] = _stored_from_decided(decision.alert)
            attempts = decision.alert.attempts
        else:
            attempts = previous.attempts if previous is not None else 0
        if decision.transition in _REPORTED_TRANSITIONS:
            if decision.alert is None:
                continue
            reported.append(
                StandingReport(
                    transition=decision.transition,
                    failure_kind=decision.alert.failure_kind,
                    detail=decision.alert.detail,
                    attempts=attempts,
                    alert=decision.alert,
                )
            )
    # Alerts for this project with no observation this tick get their absence:
    # a signature change clears the old alert while opening the new one. When
    # every observation failed to classify, nothing is seen, so nothing is
    # cleared and the failure stays loud instead of flapping.
    if seen or (clean and not observations):
        for key in [key for key in alerts if key[0] == project and key not in seen]:
            previous = alerts[key]
            try:
                clear_decision: StandingDecision = decide_publication_standing(
                    _stored_to_previous(previous), None, now=observed
                )
            except Exception as exc:  # noqa: BLE001 - keep the alert on trouble.
                log_store_failure_once(
                    "decide",
                    f"publication standing decider failed for {project}: {exc}",
                )
                continue
            if clear_decision.alert is None:
                del alerts[key]
            if clear_decision.transition == STANDING_TRANSITION_CLEARED:
                reported.append(
                    StandingReport(
                        transition=STANDING_TRANSITION_CLEARED,
                        failure_kind=previous.failure_kind,
                        detail=previous.detail,
                        attempts=previous.attempts,
                        alert=previous,
                    )
                )
    return reported


def repeat_blocked_ticks(
    alerts: dict[tuple[str, str], StoredStandingAlert],
    project: str,
    *,
    now: float | None = None,
) -> list[StandingReport]:
    """Count one skipped tick against each blocking alert.

    While an opened project-scoped alert backs off, the drain is skipped, so
    there is no fresh observation; repeating that stored observation keeps
    the attempt count current and still escalates once after 24 h. Pending
    grace alerts do not count skipped ticks as new failures. Returns reported
    transitions (at most escalations).
    """

    observed = now if now is not None else time.time()
    reported: list[StandingReport] = []
    for key in [key for key in alerts if key[0] == project]:
        stored = alerts[key]
        if (
            not stored.opened
            or not stored.project_scoped
            or stored.next_attempt_at <= observed
        ):
            continue
        observation = {
            "project": stored.project,
            "signature": stored.signature,
            "failure_kind": stored.failure_kind,
            "error_class": stored.error_class,
            "detail": stored.detail,
        }
        try:
            decision: StandingDecision = decide_publication_standing(
                _stored_to_previous(stored), observation, now=observed
            )
        except Exception as exc:  # noqa: BLE001 - keep the alert on trouble.
            log_store_failure_once(
                "decide", f"publication standing decider failed for {project}: {exc}"
            )
            continue
        if decision.alert is not None:
            alerts[key] = _stored_from_decided(decision.alert)
        if decision.transition in _REPORTED_TRANSITIONS:
            if decision.alert is None:
                continue
            reported.append(
                StandingReport(
                    transition=decision.transition,
                    failure_kind=decision.alert.failure_kind,
                    detail=decision.alert.detail,
                    attempts=decision.alert.attempts,
                    alert=decision.alert,
                )
            )
    return reported


def blocking_alerts(
    alerts: Mapping[tuple[str, str], StoredStandingAlert],
    project: str,
    now: float,
) -> list[StoredStandingAlert]:
    """Return open project-scoped alerts whose backoff has not elapsed."""

    return [
        alert
        for (owner, _), alert in alerts.items()
        if owner == project and alert.project_scoped and alert.next_attempt_at > now
    ]


def is_due(
    alerts: Mapping[tuple[str, str], StoredStandingAlert],
    project: str,
    now: float,
) -> bool:
    """Return whether *project* may drain and ring now."""

    return not blocking_alerts(alerts, project, now)


def has_open_alert_of_kind(
    alerts: Mapping[tuple[str, str], StoredStandingAlert],
    project: str,
    failure_kind: str,
) -> bool:
    """Return whether *project* already has an open alert of *failure_kind*."""

    return any(
        owner == project and alert.failure_kind == failure_kind
        for (owner, _), alert in alerts.items()
    )


def project_standing_stats(
    alerts: Mapping[tuple[str, str], StoredStandingAlert],
    project: str,
) -> dict[str, Any]:
    """Summarize open alerts for one project for the publisher heartbeat."""

    owned = [alert for (owner, _), alert in alerts.items() if owner == project]
    opened = [alert for alert in owned if alert.opened]
    due_at = [alert.next_attempt_at for alert in owned if alert.project_scoped]
    return {
        "standing_open": len(opened),
        "standing_signatures": sorted({alert.signature for alert in opened}),
        "standing_next_attempt_at": min(due_at) if due_at else None,
    }


def open_alert_count(
    alerts: Mapping[tuple[str, str], StoredStandingAlert],
) -> int:
    """Return the total number of open standing alerts."""

    return sum(alert.opened for alert in alerts.values())


__all__ = [
    "apply_project_observations",
    "blocking_alerts",
    "has_open_alert_of_kind",
    "is_due",
    "open_alert_count",
    "project_standing_stats",
    "repeat_blocked_ticks",
]
