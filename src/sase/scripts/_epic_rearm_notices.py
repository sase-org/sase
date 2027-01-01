"""Inbox notices for the ``epic_rearm`` and ``epic_liveness`` scheduler jobs.

``epic_rearm`` posts at most one notice per (project, epic, boot) and kind:

- a re-arm notice when it submits (or finds) the epic's re-arm proc;
- a live-owner notice when a dead previous-boot waiter shares its epic with a
  live agent, so the job leaves the epic to the human who took it over;
- a failure notice when a re-arm cannot be submitted or its proc failed.

It also posts one crash notice per waiter (per artifact dir) that died in
the current boot without a stop or a user kill, unless the waiter's epic is
being re-armed: same-boot deaths are never relaunched automatically.

``epic_liveness`` posts one notice per recovery attempt that ended while its
epic still needs recovery: the job does not repeat the attempt while its proc
is on record.

Epic notices jump to the land agent by name, so they open the relaunched
row; a crash notice jumps to the dead row by its artifact dir.

Each job's persisted state stops a repeat pass from posting again. Each
notice also carries a stable dedup key, and a key already in the store is
never posted twice, so lost state cannot duplicate a notice either.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from sase.core.time import get_timezone
from sase.notifications.models import Notification, normalize_notification_tags
from sase.notifications.store import load_notifications, upsert_notification

SENDER = "epic_rearm"
LIVENESS_SENDER = "epic_liveness"
_REARM_TAGS = ("epic", "rearm")
_RECOVERY_TAGS = ("epic", "recovery")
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


@dataclass(frozen=True)
class CrashNoticeTarget:
    """One waiter that crashed in the current boot, and the row it jumps to."""

    project: str
    epic_id: str
    name: str
    artifact_dir: str
    cl_name: str = ""


@dataclass(frozen=True)
class SpentRecovery:
    """One ended recovery attempt whose epic still needs recovery."""

    project: str
    epic_id: str
    proc_id: str
    created_at: str
    status: str
    machine: str
    cl_name: str = ""
    exit_code: int | None = None
    last_log_line: str = ""


def _manual_command(
    about: RearmNoticeTarget | CrashNoticeTarget | SpentRecovery,
) -> str:
    """Return the command a human runs to relaunch the epic by hand."""
    from sase.bead.recovery_queue import recovery_work_command

    return recovery_work_command(about.project, about.epic_id)


def rearm_dedup_key(project: str, epic_id: str, boot_id: str) -> str:
    return f"rearm:{project}:{epic_id}:{boot_id}"


def live_owner_dedup_key(project: str, epic_id: str, boot_id: str) -> str:
    return f"rearm-live-owner:{project}:{epic_id}:{boot_id}"


def failure_dedup_key(project: str, epic_id: str, boot_id: str) -> str:
    return f"rearm-failed:{project}:{epic_id}:{boot_id}"


def crash_dedup_key(project: str, artifact_dir: str) -> str:
    return f"rearm-crashed:{project}:{artifact_dir}"


def spent_recovery_dedup_key(proc_id: str, created_at: str) -> str:
    """Key one attempt: a pruned proc's claim can run again under the same id."""
    return f"recovery-spent:{proc_id}:{created_at}"


def _names(names: Sequence[str]) -> str:
    return ", ".join(names) if names else "none"


def _already_posted(sender: str, dedup_key: str) -> bool:
    return any(
        row.sender == sender and row.dedup_key == dedup_key
        for row in load_notifications(include_dismissed=True)
    )


def _land_jump(cl_name: str, land_agent: str) -> dict[str, str]:
    """Jump to the land agent by name: a relaunch wipes the dead row it replaces."""
    action_data: dict[str, str] = {}
    if cl_name:
        action_data["cl_name"] = cl_name
        if land_agent:
            action_data["agent_name"] = land_agent
    return action_data


def _post(
    *,
    action_data: dict[str, str],
    dedup_key: str,
    notes: list[str],
    tags: list[str],
    color: str,
    sender: str = SENDER,
    base_tags: Sequence[str] = _REARM_TAGS,
) -> bool:
    """Post one notice unless its dedup key exists; return whether it posted."""
    if _already_posted(sender, dedup_key):
        return False
    timestamp = datetime.now(get_timezone()).isoformat()
    upsert_notification(
        Notification(
            id=str(uuid4()),
            timestamp=timestamp,
            sender=sender,
            icon=_ICON,
            color=color,
            notes=notes,
            tags=normalize_notification_tags([*base_tags, *tags]),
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
        action_data=_land_jump(target.cl_name, target.land_agent),
        dedup_key=rearm_dedup_key(target.project, target.epic_id, target.boot_id),
        notes=[
            f"Epic {target.epic_id} re-armed after a reboot",
            f"Relaunching {len(slots)} agent(s): {_names(slots)}",
            f"Re-arm proc: {proc_id}",
            f"If it does not recover, run: {_manual_command(target)}",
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
        action_data=_land_jump(target.cl_name, target.land_agent),
        dedup_key=live_owner_dedup_key(target.project, target.epic_id, target.boot_id),
        notes=[
            f"Epic {target.epic_id} was not re-armed: a live agent owns it",
            f"Killed by the reboot: {_names(dead_slots)}",
            f"Still alive: {_names(live_slots)}",
            f"To relaunch the dead agents, run: {_manual_command(target)}",
        ],
        tags=["live-owner"],
        color=_COLOR_ALERT,
    )


def post_failure_notice(target: RearmNoticeTarget, *, reason: str) -> bool:
    """Say that re-arming *target*'s epic failed, and why."""
    return _post(
        action_data=_land_jump(target.cl_name, target.land_agent),
        dedup_key=failure_dedup_key(target.project, target.epic_id, target.boot_id),
        notes=[
            f"Epic {target.epic_id} could not be re-armed after a reboot",
            f"Reason: {reason}",
            f"To relaunch it by hand, run: {_manual_command(target)}",
        ],
        tags=["failed"],
        color=_COLOR_ALERT,
    )


def post_spent_recovery_notice(attempt: SpentRecovery) -> bool:
    """Say that an epic's recovery attempt ended and the epic is still open."""
    succeeded = attempt.status == "success"
    outcome = (
        "its automatic recovery ran but did not land it"
        if succeeded
        else "its automatic recovery failed"
    )
    ended = f"Recovery proc {attempt.proc_id} ended {attempt.status}"
    if attempt.exit_code:
        ended += f" (exit {attempt.exit_code})"
    notes = [
        f"Epic {attempt.epic_id} is still open: {outcome}",
        f"{ended} on {attempt.machine}",
    ]
    if attempt.last_log_line:
        notes.append(f"Last log line: {attempt.last_log_line}")
    notes.append(f"To relaunch it, run: {_manual_command(attempt)}")
    return _post(
        action_data=_land_jump(
            attempt.cl_name or attempt.project, f"{attempt.epic_id}.land"
        ),
        dedup_key=spent_recovery_dedup_key(attempt.proc_id, attempt.created_at),
        notes=notes,
        tags=["left-open" if succeeded else "failed"],
        color=_COLOR_ALERT,
        sender=LIVENESS_SENDER,
        base_tags=_RECOVERY_TAGS,
    )


def post_crash_notice(target: CrashNoticeTarget) -> bool:
    """Say that *target*'s waiter crashed in this boot and was not relaunched."""
    action_data: dict[str, str] = {}
    if target.cl_name:
        action_data["cl_name"] = target.cl_name
        action_data["raw_suffix"] = Path(target.artifact_dir).name
    return _post(
        action_data=action_data,
        dedup_key=crash_dedup_key(target.project, target.artifact_dir),
        notes=[
            f"Agent {target.name or target.artifact_dir} of epic {target.epic_id} "
            "died while waiting",
            "It died in this boot without a user kill, so it was not relaunched",
            f"To relaunch it, run: {_manual_command(target)}",
        ],
        tags=["crashed"],
        color=_COLOR_ALERT,
    )


__all__ = [
    "LIVENESS_SENDER",
    "SENDER",
    "CrashNoticeTarget",
    "RearmNoticeTarget",
    "SpentRecovery",
    "crash_dedup_key",
    "failure_dedup_key",
    "live_owner_dedup_key",
    "post_crash_notice",
    "post_failure_notice",
    "post_live_owner_notice",
    "post_rearm_notice",
    "post_spent_recovery_notice",
    "rearm_dedup_key",
    "spent_recovery_dedup_key",
]
