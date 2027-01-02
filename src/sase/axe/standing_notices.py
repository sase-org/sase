"""What SASE tells a person about a standing task, each thing once."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from uuid import uuid4

from sase.bead.model import Issue
from sase.core.time import get_timezone
from sase.notifications.models import Notification, normalize_notification_tags
from sase.notifications.store import append_notification, load_notifications

_SENDER = "axe"


def tell_set_aside(task: Issue, run: Issue, items: Sequence[str]) -> None:
    """Say that no run works on *items* for a while, after their second miss."""
    _tell_once(
        f"set-aside:{run.id}",
        f"Set aside after two misses: {', '.join(items)}",
        f"Standing task {task.id} goes on with everything else: {task.title}",
        f"What was tried: sase bead show {run.id}. "
        f"All runs: sase standing log {task.id}",
        "It comes back in seven days. To try again now: "
        f"sase standing resume {task.id}",
    )


def tell_paused(task: Issue, run: Issue, reason: str) -> None:
    """Say that SASE paused the task, so that nothing more starts for it."""
    _tell_once(
        f"paused:{run.id}",
        f"Standing task {task.id} is paused: {task.title}",
        f"Why: {reason}. The newest run is {run.id}: sase bead show {run.id}. "
        f"All runs: sase standing log {task.id}",
        f"No run starts until you resume it: sase standing resume {task.id}",
    )


def tell_queued(run: Issue, waited: str, waits: Sequence[str]) -> None:
    """Say that no agent of the run has started, and what it waits for."""
    _tell_once(
        f"queued:{run.id}",
        f"Run {run.id} has waited {waited} for its first agent: {run.title}",
        *(waits or ["Nothing says what it waits for."]),
        "To take it out of the queue: "
        f'sase bead close {run.id} -R canceled -r "Not needed"',
    )


def tell_unsettled(run: Issue, waited: str, reason: str) -> None:
    """Say that a run ended, but that nothing could tell how it went."""
    _tell_once(
        f"unsettled:{run.id}",
        f"Run {run.id} ended {waited} ago and could not be checked: {run.title}",
        f"Why: {reason}",
        "No other run starts until then. SASE keeps trying. To give up on this one: "
        f'sase bead close {run.id} -R canceled -r "Could not be checked"',
    )


def tell_unjudged(task: Issue, run: Issue, waited: str, reason: str) -> None:
    """Say that a reviewed run ended, but that nothing could tell how it went."""
    _tell_once(
        f"unsettled:{run.id}",
        f"Run {run.id} ended {waited} ago and could not be checked: {run.title}",
        f"Why: {reason}",
        "No other run starts until then. SASE keeps trying. To go on without its "
        f"verdict: sase standing resume {task.id}",
    )


def tell_missing_standing_task(routine: str, job: str) -> None:
    """Say that a scheduled job proposed agents without naming a standing task."""
    label = f"{routine}/{job}"
    _tell_once(
        f"no-standing-task:{label}",
        f"Refused scheduled agent launch for {label}: no standing task",
        "A scheduled job can start agents only through an open standing task.",
        f"To fix: add `standing: <key>` to {label} in your sase config, "
        "then run `sase standing new`.",
    )


def _tell_once(what: str, *notes: str) -> None:
    key = f"standing:{what}"
    if any(
        row.sender == _SENDER and row.dedup_key == key
        for row in load_notifications(include_dismissed=True)
    ):
        return
    append_notification(
        Notification(
            id=str(uuid4()),
            timestamp=datetime.now(get_timezone()).isoformat(),
            sender=_SENDER,
            notes=list(notes),
            tags=normalize_notification_tags(["standing"]),
            dedup_key=key,
        )
    )


__all__ = [
    "tell_missing_standing_task",
    "tell_paused",
    "tell_queued",
    "tell_set_aside",
    "tell_unjudged",
    "tell_unsettled",
]
