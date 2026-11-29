"""Standing notifications for sidecar connect and role-sync streaks.

One row per project while a typed ``repo_missing`` connect failure persists,
and one row per ``{project}:{role}`` target that has gone without a successful
sync for :data:`ROLE_STREAK_SECONDS`. Rows +1 only when the missing set or
skip status changes, never resurface, and dismiss on recovery. Lives outside
``notifications/senders.py`` so the digest-standing work can edit that file
independently.
"""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import logging
import subprocess
from uuid import uuid4

from sase._sidecar_auto_sync import SKIPPED_SYNC_STATUSES
from sase._sidecar_auto_sync_schedule import (
    DIRTY_PATH_LIMIT,
    ROLE_STREAK_SECONDS,
    ScheduleEntry,
    is_connect_schedule_key,
    project_key_from_connect_key,
)
from sase.notifications.models import Notification, normalize_notification_tags

log = logging.getLogger(__name__)

SIDECAR_ALERT_SENDER = "sidecar-auto-sync"
_CONNECT_DEDUP_PREFIX = "sidecar-connect:"
_ROLE_DEDUP_PREFIX = "sidecar-sync:"
_ALERT_COLOR = "#D14343"
_ALERT_ICON = "!"


def _connect_dedup_key(project_key: str) -> str:
    """Return the per-project connect-missing notification key."""

    return f"{_CONNECT_DEDUP_PREFIX}{project_key}:repo_missing"


def _role_dedup_key(project_key: str, role: str) -> str:
    """Return the per-role sync-streak notification key."""

    return f"{_ROLE_DEDUP_PREFIX}{project_key}:{role}"


def _project_role_from_schedule_key(key: str) -> tuple[str, str] | None:
    if is_connect_schedule_key(key) or ":" not in key:
        return None
    project_key, role = key.rsplit(":", 1)
    if not project_key or not role:
        return None
    return project_key, role


def dirty_porcelain_paths(
    clone_dir: str, *, limit: int = DIRTY_PATH_LIMIT
) -> tuple[str, ...]:
    """Return up to *limit* paths from a read-only ``git status --porcelain``.

    Never mutates the clone. An unusable git returns an empty tuple.
    """

    if not clone_dir or limit <= 0:
        return ()
    try:
        result = subprocess.run(
            [
                "git",
                "--no-optional-locks",
                "-C",
                clone_dir,
                "status",
                "--porcelain",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except Exception:  # noqa: BLE001 - listing dirt cannot fail the chop.
        return ()
    if result.returncode != 0:
        return ()
    paths: list[str] = []
    for raw_line in result.stdout.splitlines():
        line = raw_line.rstrip()
        if not line:
            continue
        path = line[3:] if len(line) > 3 else line.strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[-1]
        if path:
            paths.append(path)
        if len(paths) >= limit:
            break
    return tuple(paths)


def _role_streak_due(entry: ScheduleEntry, *, now: datetime) -> bool:
    if entry.last_status not in SKIPPED_SYNC_STATUSES:
        return False
    first_failed_at = entry.first_failed_at
    if first_failed_at is None:
        return entry.failures > 0
    return now - first_failed_at >= timedelta(seconds=ROLE_STREAK_SECONDS)


def _label(project_key: str, labels: Mapping[str, str] | None) -> str:
    if labels and project_key in labels and labels[project_key]:
        return labels[project_key]
    return project_key


def _timestamp(now: datetime) -> str:
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    return now.astimezone(UTC).isoformat()


def _upsert(
    *,
    dedup_key: str,
    notes: list[str],
    timestamp: str,
    plus_one_note: str,
) -> str | None:
    from sase.notifications.store import upsert_notification

    notification = Notification(
        id=str(uuid4()),
        timestamp=timestamp,
        sender=SIDECAR_ALERT_SENDER,
        icon=_ALERT_ICON,
        color=_ALERT_COLOR,
        notes=notes,
        tags=normalize_notification_tags(["sidecar", "auto-sync"]),
        dedup_key=dedup_key,
    )
    outcome = upsert_notification(
        notification,
        plus_one_note=plus_one_note,
        plus_one_timestamp=timestamp,
    )
    return getattr(outcome, "action", None)


def _dismiss_dedup_keys(live_keys: set[str]) -> None:
    from sase.notifications.store import load_notifications, mark_many_dismissed

    try:
        rows = load_notifications()
    except Exception as exc:  # noqa: BLE001 - alerts fail open.
        log.warning("Could not load sidecar auto-sync notifications: %s", exc)
        return
    stale_ids = [
        row.id
        for row in rows
        if row.sender == SIDECAR_ALERT_SENDER
        and row.dedup_key
        and (
            row.dedup_key.startswith(_CONNECT_DEDUP_PREFIX)
            or row.dedup_key.startswith(_ROLE_DEDUP_PREFIX)
        )
        and row.dedup_key not in live_keys
        and not row.dismissed
    ]
    if not stale_ids:
        return
    try:
        mark_many_dismissed(stale_ids)
    except Exception as exc:  # noqa: BLE001 - alerts fail open.
        log.warning("Could not dismiss recovered sidecar auto-sync rows: %s", exc)


def _connect_notes(
    project_key: str, entry: ScheduleEntry, labels: Mapping[str, str] | None
) -> list[str]:
    name = _label(project_key, labels)
    repos = (
        ", ".join(entry.missing_repos)
        if entry.missing_repos
        else "required sidecar repositories"
    )
    root = entry.project_root or "<primary>"
    return [
        f"Sidecar repositories for {name} do not exist remotely.",
        f"Missing: {repos}",
        (
            f"Run `sase repo init` in {root} from a terminal to create them, "
            f"or `sase project disable {name}` to stop using this project on "
            "this machine."
        ),
    ]


def _role_remedy(status: str) -> str:
    if status == "dirty":
        return (
            "Commit, stash, or copy aside the listed paths in that clone; "
            "machine auto-sync never mutates a dirty primary sidecar."
        )
    if status == "diverged":
        return (
            "Resolve the divergence in that clone; machine auto-sync never "
            "resets a primary sidecar."
        )
    if status == "detached":
        return "Check out a tracking branch in that clone so auto-sync can fast-forward it."
    if status == "no_upstream":
        return "Set an upstream on that clone's current branch."
    if status == "remote_mismatch":
        return "Point that clone's origin at the configured sidecar remote."
    return "Inspect that clone; machine auto-sync leaves skipped primaries untouched."


def _role_notes(
    project_key: str,
    role: str,
    entry: ScheduleEntry,
    labels: Mapping[str, str] | None,
) -> list[str]:
    name = _label(project_key, labels)
    status = entry.last_status or "skipped"
    clone = entry.clone_dir or "<clone>"
    notes = [
        f"{name}:{role} has not synced successfully for at least 6 hours.",
        f"Status: {status}",
        f"Clone: {clone}",
    ]
    if status == "dirty" and entry.dirty_paths:
        listed = ", ".join(entry.dirty_paths)
        extra = "" if len(entry.dirty_paths) < DIRTY_PATH_LIMIT else " (truncated)"
        notes.append(f"Dirty paths{extra}: {listed}")
    notes.append(_role_remedy(status))
    return notes


def reconcile_sidecar_alerts(
    schedule_state: MutableMapping[str, ScheduleEntry],
    *,
    now: datetime,
    project_labels: Mapping[str, str] | None = None,
) -> bool:
    """Open, +1, or dismiss standing sidecar rows from *schedule_state*.

    Mutates announced-* fields on entries it notifies. Returns True when the
    schedule needs another persist. Notification trouble is logged once per
    failure and never raises.
    """

    live_keys: set[str] = set()
    changed = False
    timestamp = _timestamp(now)

    try:
        for key, entry in list(schedule_state.items()):
            if is_connect_schedule_key(key):
                if entry.last_reason != "repo_missing":
                    continue
                project_key = project_key_from_connect_key(key)
                dedup = _connect_dedup_key(project_key)
                live_keys.add(dedup)
                if entry.announced_missing_repos == entry.missing_repos:
                    continue
                plus_one = (
                    "missing set changed: " + ", ".join(entry.missing_repos)
                    if entry.missing_repos
                    else "missing sidecar repositories changed"
                )
                action = _upsert(
                    dedup_key=dedup,
                    notes=_connect_notes(project_key, entry, project_labels),
                    timestamp=timestamp,
                    plus_one_note=plus_one,
                )
                if action == "skipped_dismissed":
                    continue
                schedule_state[key] = replace(
                    entry, announced_missing_repos=entry.missing_repos
                )
                changed = True
                continue

            parsed = _project_role_from_schedule_key(key)
            if parsed is None or not _role_streak_due(entry, now=now):
                continue
            project_key, role = parsed
            dedup = _role_dedup_key(project_key, role)
            live_keys.add(dedup)
            if (
                entry.announced_status == entry.last_status
                and entry.announced_dirty_paths == entry.dirty_paths
            ):
                continue
            plus_one = f"still {entry.last_status or 'skipped'}"
            action = _upsert(
                dedup_key=dedup,
                notes=_role_notes(project_key, role, entry, project_labels),
                timestamp=timestamp,
                plus_one_note=plus_one,
            )
            if action == "skipped_dismissed":
                continue
            schedule_state[key] = replace(
                entry,
                announced_status=entry.last_status,
                announced_dirty_paths=entry.dirty_paths,
            )
            changed = True
    except Exception as exc:  # noqa: BLE001 - alerts fail open.
        log.warning("Could not store sidecar auto-sync notifications: %s", exc)
        return changed

    _dismiss_dedup_keys(live_keys)
    return changed


__all__ = [
    "SIDECAR_ALERT_SENDER",
    "dirty_porcelain_paths",
    "reconcile_sidecar_alerts",
]
