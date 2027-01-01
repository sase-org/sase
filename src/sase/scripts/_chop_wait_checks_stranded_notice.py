"""Stranded-bead wait notifications for wait_checks.

Each stranded bead with live waiters gets one row keyed
``wait_checks:stranded-bead:{project}:{bead_id}``. Rows this job dismisses
carry a reversible marker, so only its own dismissals are ever restored.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from sase.bead.stranded_presentation import (
    stranded_age_label,
    stranded_cause_sentence,
)
from sase.core.stranded_work_facade import StrandedWorkVerdict
from sase.core.time import get_timezone
from sase.notifications.models import Notification, normalize_notification_tags
from sase.notifications.store import (
    load_notifications,
    reconcile_notification_rows,
    upsert_notification,
)
from sase.scripts._chop_wait_checks_common import (
    WAIT_CHECKS_SENDER,
    StrandedBeadWaiter,
)

_STRANDED_BEAD_DEDUP_PREFIX = "wait_checks:stranded-bead:"
_STRANDED_AUTO_DISMISSED_ACTION_DATA_KEY = "wait_checks_auto_dismissed"


def stranded_bead_wait_dedup_key(project: str, bead_id: str) -> str:
    """Return the single shared wait notification key for a stranded bead."""
    return f"{_STRANDED_BEAD_DEDUP_PREFIX}{project}:{bead_id}"


def _parse_stranded_bead_wait_dedup_key(key: str | None) -> tuple[str, str] | None:
    """Return ``(project, bead_id)`` from a canonical stranded-bead wait key."""
    if not isinstance(key, str) or not key.startswith(_STRANDED_BEAD_DEDUP_PREFIX):
        return None
    remainder = key.removeprefix(_STRANDED_BEAD_DEDUP_PREFIX)
    project, sep, bead_id = remainder.partition(":")
    project = project.strip()
    bead_id = bead_id.strip()
    if not sep or not project or not bead_id:
        return None
    return project, bead_id


def outstanding_stranded_bead_wait_targets() -> dict[str, set[str]]:
    """Group visible or reversibly dismissed alerts by project and bead ID."""
    targets: dict[str, set[str]] = {}
    for row in load_notifications(include_dismissed=True):
        if row.sender != WAIT_CHECKS_SENDER:
            continue
        if (
            row.dismissed
            and row.action_data.get(_STRANDED_AUTO_DISMISSED_ACTION_DATA_KEY) != "true"
        ):
            continue
        parsed = _parse_stranded_bead_wait_dedup_key(row.dedup_key)
        if parsed is None:
            continue
        project, bead_id = parsed
        targets.setdefault(project, set()).add(bead_id)
    return targets


def upsert_stranded_bead_wait_notification(
    project: str,
    verdict: StrandedWorkVerdict,
    title: str,
    waiters: tuple[StrandedBeadWaiter, ...],
    *,
    now: float,
) -> None:
    """Upsert one notification for a stranded bead with live waiters."""
    timestamp = datetime.now(get_timezone()).isoformat()
    waiter_lines = [
        f"{waiter.name} ({waiter.artifact_dir})"
        for waiter in sorted(waiters, key=lambda item: (item.name, item.artifact_dir))
    ]
    last_turn = verdict.last_turn or "unknown"
    age = stranded_age_label(verdict.since, now)
    last_turn_note = f"Last turn: {last_turn}"
    if age:
        last_turn_note += f" ({age} ago)"
    notes = [
        f"Stranded bead: {verdict.bead_id} — {title or '(untitled)'}",
        f"Cause: {stranded_cause_sentence(verdict)}",
        last_turn_note,
        f"Waiters blocked: {', '.join(waiter_lines)}",
    ]
    if verdict.kind == "phase":
        if verdict.parent_id:
            from sase.bead.recovery_queue import recovery_work_command

            notes.append(
                f"Relaunch with: `{recovery_work_command(project, verdict.parent_id)}` "
                "(relaunches every non-closed phase and the land agent)."
            )
        else:
            notes.append(
                "Relaunch the parent epic with `sase bead work <epic-id> "
                "--yes-to-all` (relaunches every non-closed phase and the land agent)."
            )
    else:
        notes.append(f"Relaunch with: `sase bead work {verdict.bead_id} --yes`.")
    notes.append(
        f"When the work is actually done, close it with `sase bead close "
        f'{verdict.bead_id} --note "<what you verified>"`.'
    )

    files = [waiter.artifact_dir for waiter in waiters]
    if verdict.last_turn_artifact_dir:
        files.append(verdict.last_turn_artifact_dir)
    action = None
    action_data: dict[str, str] = {}
    if verdict.last_turn and verdict.last_turn_artifact_dir:
        action = "JumpToAgent"
        action_data = {
            "cl_name": verdict.last_turn,
            "raw_suffix": Path(verdict.last_turn_artifact_dir).name,
        }
    existing = next(
        (
            row
            for row in load_notifications(include_dismissed=True)
            if row.sender == WAIT_CHECKS_SENDER
            and row.dedup_key == stranded_bead_wait_dedup_key(project, verdict.bead_id)
        ),
        None,
    )
    notification = Notification(
        id=existing.id if existing is not None else str(uuid4()),
        timestamp=timestamp,
        sender=WAIT_CHECKS_SENDER,
        icon="!",
        color="#D14343",
        notes=notes,
        files=list(dict.fromkeys(files)),
        tags=normalize_notification_tags(["wait", "blocked", "stranded"]),
        action=action,
        action_data=action_data,
        dedup_key=stranded_bead_wait_dedup_key(project, verdict.bead_id),
    )
    if (
        existing is not None
        and existing.dismissed
        and existing.action_data.get(_STRANDED_AUTO_DISMISSED_ACTION_DATA_KEY) == "true"
    ):
        action_data = dict(notification.action_data)
        action_data.pop(_STRANDED_AUTO_DISMISSED_ACTION_DATA_KEY, None)
        notification = replace(
            notification,
            timestamp=existing.timestamp,
            action_data=action_data,
            dismissed=False,
            dismissed_at=None,
            read=False,
        )
        reconcile_notification_rows(
            [notification],
            reversible_dismiss_marker_key=_STRANDED_AUTO_DISMISSED_ACTION_DATA_KEY,
            refresh_files=True,
        )
        return
    upsert_notification(
        notification,
        plus_one_note=f"Still blocked waiters: {', '.join(waiter_lines)}",
        plus_one_timestamp=timestamp,
    )


def reconcile_stranded_bead_wait_notifications(
    dismiss_dedup_keys: set[str],
    *,
    restore_dedup_keys: set[str] | None = None,
) -> int:
    """Dismiss resolved rows and restore only dismissals owned by this job."""
    restore_dedup_keys = restore_dedup_keys or set()
    if not dismiss_dedup_keys and not restore_dedup_keys:
        return 0
    changed = 0
    rows_to_write: list[Notification] = []
    for row in load_notifications(include_dismissed=True):
        if row.sender != WAIT_CHECKS_SENDER:
            continue
        if row.dedup_key in restore_dedup_keys:
            if row.action_data.get(_STRANDED_AUTO_DISMISSED_ACTION_DATA_KEY) != "true":
                continue
            action_data = dict(row.action_data)
            action_data.pop(_STRANDED_AUTO_DISMISSED_ACTION_DATA_KEY, None)
            rows_to_write.append(
                replace(
                    row,
                    action_data=action_data,
                    dismissed=False,
                    dismissed_at=None,
                    read=False,
                )
            )
            changed += 1
            continue
        if row.dedup_key not in dismiss_dedup_keys or row.dismissed:
            continue
        rows_to_write.append(
            replace(
                row,
                dismissed=True,
                action_data={
                    **row.action_data,
                    _STRANDED_AUTO_DISMISSED_ACTION_DATA_KEY: "true",
                },
            )
        )
        changed += 1
    if rows_to_write:
        reconcile_notification_rows(
            rows_to_write,
            reversible_dismiss_marker_key=_STRANDED_AUTO_DISMISSED_ACTION_DATA_KEY,
            refresh_files=True,
        )
    return changed


__all__ = [
    "outstanding_stranded_bead_wait_targets",
    "reconcile_stranded_bead_wait_notifications",
    "stranded_bead_wait_dedup_key",
    "upsert_stranded_bead_wait_notification",
]
