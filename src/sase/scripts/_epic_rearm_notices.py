"""Inbox notices for the ``epic_rearm`` scheduler job.

The job posts at most one notice per (project, epic, boot) and kind:

- a re-arm notice when it submits (or finds) the epic's re-arm proc;
- a live-owner notice when a dead previous-boot waiter shares its epic with a
  live agent, so the job leaves the epic to the human who took it over;
- a failure notice when a re-arm cannot be submitted or its proc failed.

The job's persisted state stops a repeat pass from posting again. Each
notice also carries a stable dedup key, and a key already in the store is
never posted twice, so lost state cannot duplicate a notice either.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from sase.core.time import get_timezone
from sase.notifications.models import Notification, normalize_notification_tags
from sase.notifications.store import load_notifications, upsert_notification

SENDER = "epic_rearm"
_ICON = "↻"
_COLOR_INFO = "#3B82F6"
_COLOR_ALERT = "#D14343"


@dataclass(frozen=True)
class RearmNoticeTarget:
    """The epic a notice is about and the agent row it jumps to."""

    project: str
    epic_id: str
    boot_id: str
    cl_name: str = ""
    land_agent: str = ""


def _manual_command(epic_id: str) -> str:
    """Return the command a human runs to re-arm *epic_id* by hand."""
    return f"sase bead work {epic_id} --yes-to-all"


def rearm_dedup_key(project: str, epic_id: str, boot_id: str) -> str:
    return f"rearm:{project}:{epic_id}:{boot_id}"


def live_owner_dedup_key(project: str, epic_id: str, boot_id: str) -> str:
    return f"rearm-live-owner:{project}:{epic_id}:{boot_id}"


def failure_dedup_key(project: str, epic_id: str, boot_id: str) -> str:
    return f"rearm-failed:{project}:{epic_id}:{boot_id}"


def _names(names: Sequence[str]) -> str:
    return ", ".join(names) if names else "none"


def _already_posted(dedup_key: str) -> bool:
    return any(
        row.sender == SENDER and row.dedup_key == dedup_key
        for row in load_notifications(include_dismissed=True)
    )


def _post(
    target: RearmNoticeTarget,
    *,
    dedup_key: str,
    notes: list[str],
    tags: list[str],
    color: str,
) -> bool:
    """Post one notice unless its dedup key exists; return whether it posted."""
    if _already_posted(dedup_key):
        return False
    action_data: dict[str, str] = {}
    if target.cl_name:
        action_data["cl_name"] = target.cl_name
        if target.land_agent:
            action_data["agent_name"] = target.land_agent
    timestamp = datetime.now(get_timezone()).isoformat()
    upsert_notification(
        Notification(
            id=str(uuid4()),
            timestamp=timestamp,
            sender=SENDER,
            icon=_ICON,
            color=color,
            notes=notes,
            tags=normalize_notification_tags(["epic", "rearm", *tags]),
            action="JumpToAgent" if action_data else None,
            action_data=action_data,
            dedup_key=dedup_key,
        ),
        # Only reached when another writer raced this check: corroborate it.
        plus_one_note=notes[0],
        plus_one_timestamp=timestamp,
    )
    return True


def post_rearm_notice(
    target: RearmNoticeTarget, *, slots: Sequence[str], proc_id: str
) -> bool:
    """Say that *target*'s epic was re-armed after a reboot."""
    return _post(
        target,
        dedup_key=rearm_dedup_key(target.project, target.epic_id, target.boot_id),
        notes=[
            f"Epic {target.epic_id} re-armed after a reboot",
            f"Relaunching {len(slots)} agent(s): {_names(slots)}",
            f"Re-arm proc: {proc_id}",
            f"If it does not recover, run: {_manual_command(target.epic_id)}",
        ],
        tags=[],
        color=_COLOR_INFO,
    )


def post_live_owner_notice(
    target: RearmNoticeTarget,
    *,
    dead_slots: Sequence[str],
    live_slots: Sequence[str],
) -> bool:
    """Say that a live agent owns an epic whose waiters a reboot killed."""
    return _post(
        target,
        dedup_key=live_owner_dedup_key(target.project, target.epic_id, target.boot_id),
        notes=[
            f"Epic {target.epic_id} was not re-armed: a live agent owns it",
            f"Killed by the reboot: {_names(dead_slots)}",
            f"Still alive: {_names(live_slots)}",
            f"To relaunch the dead agents, run: {_manual_command(target.epic_id)}",
        ],
        tags=["live-owner"],
        color=_COLOR_ALERT,
    )


def post_failure_notice(target: RearmNoticeTarget, *, reason: str) -> bool:
    """Say that re-arming *target*'s epic failed, and why."""
    return _post(
        target,
        dedup_key=failure_dedup_key(target.project, target.epic_id, target.boot_id),
        notes=[
            f"Epic {target.epic_id} could not be re-armed after a reboot",
            f"Reason: {reason}",
            f"To relaunch it by hand, run: {_manual_command(target.epic_id)}",
        ],
        tags=["failed"],
        color=_COLOR_ALERT,
    )


__all__ = [
    "SENDER",
    "RearmNoticeTarget",
    "failure_dedup_key",
    "live_owner_dedup_key",
    "post_failure_notice",
    "post_live_owner_notice",
    "post_rearm_notice",
    "rearm_dedup_key",
]
