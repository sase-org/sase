"""Rust-backed JSONL notification storage."""

import logging
import os
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from sase.core.paths import sase_subdir
from sase.notifications.models import Notification
from sase.notifications.payloads import DEFAULT_NOTIFICATION_PAYLOAD_LIMIT_BYTES

log = logging.getLogger(__name__)

NOTIFICATIONS_DIR: str | None = None
NOTIFICATIONS_FILE: str | None = None


# Process-local cache of the parsed notifications file. Keyed by a
# (size, mtime_ns, inode, include_dismissed) tuple so cross-process writes
# (e.g. a Telegram callback updating a notification) invalidate naturally
# via the stat() check; in-process writes invalidate explicitly.
_LOAD_CACHE: dict[tuple[int, int, int, bool], list[Notification]] = {}


def _invalidate_load_cache() -> None:
    """Drop the cached parse — call after any in-process write."""
    _LOAD_CACHE.clear()
    from sase.core.notification_store_facade import (
        invalidate_notification_snapshot_cache,
    )

    invalidate_notification_snapshot_cache()


def _notifications_dir() -> str:
    return NOTIFICATIONS_DIR or str(sase_subdir("notifications"))


def _notifications_file() -> str:
    return NOTIFICATIONS_FILE or os.path.join(
        _notifications_dir(), "notifications.jsonl"
    )


def _notifications_path() -> Path:
    return Path(_notifications_file())


def notifications_file_path() -> Path:
    """Return the configured notification JSONL path without touching disk."""
    return _notifications_path()


def _ensure_notifications_dir() -> None:
    os.makedirs(_notifications_dir(), exist_ok=True)


def _clone_notification(notification: Notification) -> Notification:
    return Notification(
        id=notification.id,
        timestamp=notification.timestamp,
        sender=notification.sender,
        icon=notification.icon,
        color=notification.color,
        notes=notification.notes,
        files=notification.files,
        tags=notification.tags,
        action=notification.action,
        action_data=notification.action_data,
        read=notification.read,
        dismissed=notification.dismissed,
        silent=notification.silent,
        muted=notification.muted,
        snooze_until=notification.snooze_until,
        resurfaced_at=notification.resurfaced_at,
        dismissed_at=notification.dismissed_at,
        plus_ones=notification.plus_ones,
        plus_ones_dropped=notification.plus_ones_dropped,
        dedup_key=notification.dedup_key,
    )


def _clone_notifications(notifications: list[Notification]) -> list[Notification]:
    return [_clone_notification(n) for n in notifications]


def _rust_append_notification(
    path: Path,
    notification: Notification,
    *,
    externalize_limit_bytes: int | None = None,
) -> Any:
    from sase.core import notification_store_facade

    if externalize_limit_bytes is not None:
        from sase.core.notification_store_wire import NotificationAppendRequestWire

        return notification_store_facade.append_notification_with_options(
            path,
            NotificationAppendRequestWire(
                notification=notification,
                externalize_limit_bytes=externalize_limit_bytes,
            ),
            counts_only=True,
        )
    return notification_store_facade.append_notification_counts(path, notification)


def _rust_apply_notification_state_update(
    path: Path, update: Any, *, include_notifications: bool = False
) -> Any:
    from sase.core import notification_store_facade

    if include_notifications:
        return notification_store_facade.apply_notification_state_update(path, update)
    return notification_store_facade.apply_notification_state_update_counts(
        path, update
    )


def _rust_read_notifications_snapshot(
    path: Path,
    include_dismissed: bool = False,
    expire_due_snoozes: bool = False,
) -> Any:
    from sase.core import notification_store_facade

    return notification_store_facade.read_notifications_snapshot(
        path, include_dismissed, expire_due_snoozes
    )


def _rust_read_current_notifications_snapshot(
    path: Path,
    include_dismissed: bool = False,
) -> Any:
    from sase.core import notification_store_facade

    return notification_store_facade.read_current_notifications_snapshot(
        path, include_dismissed
    )


def _rust_rewrite_notifications(path: Path, notifications: list[Notification]) -> Any:
    from sase.core.notification_store_facade import rewrite_notifications_counts

    return rewrite_notifications_counts(path, notifications)


def _state_update(**kwargs: Any) -> Any:
    from sase.core import notification_store_wire

    return notification_store_wire.NotificationStateUpdateWire(**kwargs)


def _agent_key(cl_name: str, raw_suffix: str | None = None) -> Any:
    from sase.core import notification_store_wire

    return notification_store_wire.NotificationAgentKeyWire(
        cl_name=cl_name, raw_suffix=raw_suffix
    )


def _apply_state_update(update: Any, *, include_notifications: bool = False) -> Any:
    outcome = _rust_apply_notification_state_update(
        _notifications_path(), update, include_notifications=include_notifications
    )
    if outcome.rewritten or outcome.changed_count > 0:
        _invalidate_load_cache()
    return outcome


def append_notification(
    n: Notification,
    *,
    externalize_limit_bytes: int | None = DEFAULT_NOTIFICATION_PAYLOAD_LIMIT_BYTES,
) -> None:
    """Append a notification as a JSON line through the Rust store."""
    _ensure_notifications_dir()
    _rust_append_notification(
        _notifications_path(),
        n,
        externalize_limit_bytes=externalize_limit_bytes,
    )
    try:
        from sase.notifications.pending_actions import register_notification

        register_notification(n)
    except Exception:
        log.warning("Failed to register pending notification action", exc_info=True)
    _invalidate_load_cache()


def append_notification_plus_one(
    *,
    note: str,
    sender: str,
    timestamp: str,
    notification_id: str | None = None,
    dedup_key: str | None = None,
    plus_one_dismissed: bool = False,
    coalesce_window_seconds: int | None = None,
) -> Any:
    """Append one +1 by id or ``(sender, dedup_key)`` through the Rust store.

    Exactly one of ``notification_id``/``dedup_key`` addresses the target row.
    """
    from sase.core import notification_store_facade
    from sase.core.notification_store_wire import NotificationPlusOneRequestWire

    request = NotificationPlusOneRequestWire(
        id=notification_id,
        dedup_key=dedup_key,
        timestamp=timestamp,
        sender=sender,
        note=note,
        plus_one_dismissed=plus_one_dismissed,
        coalesce_window_seconds=coalesce_window_seconds,
    )
    outcome = notification_store_facade.append_notification_plus_one(
        _notifications_path(), request
    )
    if outcome.action == "applied":
        _invalidate_load_cache()
    return outcome


def upsert_notification(
    n: Notification,
    *,
    plus_one_note: str | None = None,
    plus_one_timestamp: str | None = None,
    supersedes: str | None = None,
    plus_one_dismissed: bool = False,
    coalesce_window_seconds: int | None = None,
    externalize_limit_bytes: int | None = DEFAULT_NOTIFICATION_PAYLOAD_LIMIT_BYTES,
) -> Any:
    """Create ``n``, or +1 the row matching ``(n.sender, n.dedup_key)``.

    No ``n.dedup_key`` is today's plain create. A matching key appends a +1
    with ``plus_one_note`` instead of creating; ``supersedes`` retires rows
    matching an older dedup key on the create branch only.
    """
    from sase.core import notification_store_facade
    from sase.core.notification_store_wire import NotificationUpsertRequestWire

    _ensure_notifications_dir()
    request = NotificationUpsertRequestWire(
        notification=n,
        plus_one_note=plus_one_note,
        plus_one_timestamp=plus_one_timestamp,
        supersedes=supersedes,
        plus_one_dismissed=plus_one_dismissed,
        coalesce_window_seconds=coalesce_window_seconds,
        externalize_limit_bytes=externalize_limit_bytes,
    )
    outcome = notification_store_facade.upsert_notification(
        _notifications_path(), request
    )
    if outcome.action in {"coalesced", "skipped_dismissed"}:
        return outcome
    if outcome.action == "created":
        try:
            from sase.notifications.pending_actions import register_notification

            register_notification(n)
        except Exception:
            log.warning("Failed to register pending notification action", exc_info=True)
    _invalidate_load_cache()
    return outcome


def append_notification_strict(n: Notification) -> None:
    """Append a gate notification and require pending registration to succeed.

    Unlike the compatibility-oriented :func:`append_notification`, this function
    deliberately propagates pending-store failures so the gate service can
    compensate an already-appended row instead of reporting partial success.
    """
    _ensure_notifications_dir()
    _rust_append_notification(
        _notifications_path(),
        n,
        externalize_limit_bytes=DEFAULT_NOTIFICATION_PAYLOAD_LIMIT_BYTES,
    )
    _invalidate_load_cache()
    from sase.notifications.pending_actions import register_notification

    register_notification(n)


def load_notifications(include_dismissed: bool = False) -> list[Notification]:
    """Load notifications from the JSONL file with shared locking.

    Skips invalid lines silently. Results are cached per-process and keyed
    by file (size, mtime_ns, inode); cross-process writes invalidate the
    cache via the stat check, in-process writes invalidate explicitly.
    Returned ``Notification`` instances are fresh copies, so callers may
    mutate top-level fields without corrupting the cache.
    """
    path = _notifications_path()
    try:
        st = path.stat()
    except FileNotFoundError:
        return []

    key = (st.st_size, st.st_mtime_ns, st.st_ino, include_dismissed)
    cached = _LOAD_CACHE.get(key)
    if cached is not None:
        return _clone_notifications(cached)

    snapshot = _rust_read_notifications_snapshot(path, include_dismissed)
    notifications = snapshot.notifications

    # Drop any prior entries — only the latest stat is interesting and
    # this keeps the cache size bounded across long-running processes.
    _LOAD_CACHE.clear()
    _LOAD_CACHE[key] = notifications
    return _clone_notifications(notifications)


def read_notification_snapshot(
    include_dismissed: bool = False,
    expire_due_snoozes: bool = False,
) -> Any:
    """Read a Rust-backed notification snapshot for count-sensitive callers."""
    if expire_due_snoozes:
        snapshot = _rust_read_current_notifications_snapshot(
            _notifications_path(), include_dismissed
        )
    else:
        snapshot = _rust_read_notifications_snapshot(
            _notifications_path(), include_dismissed
        )
    if snapshot.expired_ids:
        _invalidate_load_cache()
    return snapshot


def read_current_notification_snapshot(
    include_dismissed: bool = False,
) -> Any:
    """Read the current inbox state after atomically reconciling snoozes."""
    snapshot = _rust_read_current_notifications_snapshot(
        _notifications_path(), include_dismissed
    )
    if snapshot.expired_ids:
        _invalidate_load_cache()
    return snapshot


def rewrite_notifications(notifications: list[Notification]) -> None:
    """Rewrite the entire notifications file through the Rust store.

    WARNING: never use this for read-modify-write reconciliation. The
    caller's rows win on id collision, so any dismissal committed between
    the load and this write is silently undone. Reconciliation paths must
    use :func:`reconcile_notification_rows`, which re-reads under the store
    lock and refreshes only the rows it owns. This helper remains for
    migrations, tests, and other whole-store rewrites only.
    """
    _ensure_notifications_dir()
    _rust_rewrite_notifications(_notifications_path(), notifications)
    _invalidate_load_cache()


def reconcile_notification_rows(
    notifications: list[Notification],
    *,
    reversible_dismiss_marker_key: str | None = None,
    resurface_on_change_key: str | None = None,
    semantic_change_key: str | None = None,
    legacy_entry_key: str | None = None,
    refresh_files: bool = False,
    externalize_limit_bytes: int | None = DEFAULT_NOTIFICATION_PAYLOAD_LIMIT_BYTES,
) -> Any:
    """Create or refresh only ``notifications`` through the Rust store.

    The Rust core re-reads the file under its exclusive lock and copies
    just the reconciler-owned fields from each input row, so dismissals
    committed by other writers after the caller's snapshot read survive.
    ``reversible_dismiss_marker_key`` names the ``action_data`` key whose
    ``"true"`` value marks a dismissal this caller owns (and may resurface
    or re-apply); without it every dismissal stays as it is on disk.
    ``resurface_on_change_key`` names the ``action_data`` key holding the
    row's content revision: when an input row's value differs from the
    on-disk value, the row takes the input's ``read``, ``dismissed``, and
    ``resurfaced_at``, so a new revision resurfaces even a user dismissal;
    older cores ignore it because the wire omits it when unset.
    ``semantic_change_key`` names an optional digest whose equal values keep
    on-disk browsing even when the raw revision moved; ``legacy_entry_key``
    names the JSON entry used when that digest is a new baseline.
    ``refresh_files`` merges the input row's ``files`` union when true;
    older cores never see the field because the wire omits it when false.
    Returns the core outcome with created/updated/dismissed/resurfaced
    counts.
    """
    from sase.core import notification_store_facade
    from sase.core.notification_store_wire import NotificationReconcileRequestWire

    _ensure_notifications_dir()
    request = NotificationReconcileRequestWire(
        notifications=tuple(notifications),
        reversible_dismiss_marker_key=reversible_dismiss_marker_key,
        resurface_on_change_key=resurface_on_change_key,
        semantic_change_key=semantic_change_key,
        legacy_entry_key=legacy_entry_key,
        refresh_files=refresh_files,
        externalize_limit_bytes=externalize_limit_bytes,
    )
    outcome = notification_store_facade.reconcile_notification_rows(
        _notifications_path(), request
    )
    if outcome.changed:
        _invalidate_load_cache()
    return outcome


def compact_notification_store(
    *,
    externalize_limit_bytes: int | None = DEFAULT_NOTIFICATION_PAYLOAD_LIMIT_BYTES,
) -> Any:
    """Archive old dismissed rows out of the live store.

    Housekeeping only: the TUI refresh path must not invoke this. The Rust
    store still compact-on-read when thresholds are met; this entry point
    forces that pass off the interactive cadence.
    """
    from sase.core.notification_store_facade import (
        compact_notification_store as compact_store,
    )

    _ensure_notifications_dir()
    outcome = compact_store(
        _notifications_path(), externalize_limit_bytes=externalize_limit_bytes
    )
    _invalidate_load_cache()
    return outcome


def mark_read(notification_id: str) -> bool:
    """Mark a notification as read. Returns True if found."""
    outcome = _apply_state_update(_state_update(kind="mark_read", id=notification_id))
    return outcome.matched_count > 0


def mark_dismissed(notification_id: str) -> bool:
    """Mark a notification as dismissed. Returns True if found."""
    outcome = _apply_state_update(
        _state_update(kind="mark_dismissed", id=notification_id)
    )
    return outcome.matched_count > 0


def mark_many_dismissed(notification_ids: Iterable[str]) -> int:
    """Mark notifications as dismissed. Returns the number of found rows."""
    ids = tuple(notification_ids)
    if not ids:
        return 0
    outcome = _apply_state_update(_state_update(kind="mark_many_dismissed", ids=ids))
    return int(outcome.matched_count)


def mark_undismissed(notification_id: str) -> bool:
    """Restore a dismissed notification to the visible inbox.

    Returns True if the id was found, even when it was already visible.
    """
    outcome = _apply_state_update(
        _state_update(kind="mark_undismissed", id=notification_id)
    )
    return outcome.matched_count > 0


def restore_dismissed_notification(notification_id: str) -> bool:
    """Restore one dismissed row, proving this call changed it.

    Returns True only when the store reports a changed write. A matched
    but already-visible row returns False: matching alone never proves
    this invocation restored the row, so only a changed write earns the
    once-per-acceptance resurface mark.
    """
    outcome = _apply_state_update(
        _state_update(kind="mark_undismissed", id=notification_id)
    )
    return int(getattr(outcome, "changed_count", 0)) > 0


def mark_many_undismissed(notification_ids: Iterable[str]) -> int:
    """Restore dismissed notifications. Returns the number of found rows."""
    ids = tuple(notification_ids)
    if not ids:
        return 0
    outcome = _apply_state_update(_state_update(kind="mark_many_undismissed", ids=ids))
    return int(outcome.matched_count)


def mark_many_muted(notification_ids: Iterable[str], muted: bool = True) -> int:
    """Set muted state for notifications. Returns the number of found rows."""
    ids = tuple(notification_ids)
    if not ids:
        return 0
    outcome = _apply_state_update(
        _state_update(kind="mark_many_muted", ids=ids, muted=muted)
    )
    return int(outcome.matched_count)


def mark_muted(notification_id: str, muted: bool = True) -> bool:
    """Set the muted state of a notification. Returns True if found.

    Unmuting (``muted=False``) also clears any pending ``snooze_until`` —
    snooze is mute-with-a-timer, so unmuting cancels the timer.
    """
    outcome = _apply_state_update(
        _state_update(kind="mark_muted", id=notification_id, muted=muted)
    )
    return outcome.matched_count > 0


def mark_many_snoozed(notification_ids: Iterable[str], until: datetime) -> int:
    """Snooze notifications until ``until``. Returns the number of found rows."""
    ids = tuple(notification_ids)
    if not ids:
        return 0
    outcome = _apply_state_update(
        _state_update(kind="mark_many_snoozed", ids=ids, until=until.isoformat())
    )
    return int(outcome.matched_count)


def mark_snoozed(notification_id: str, until: datetime) -> bool:
    """Snooze a notification until ``until``. Returns True if found.

    Snooze is implemented as ``muted=True`` plus a ``snooze_until`` ISO
    timestamp; the next expiry pass flips it back to ``muted=False`` and
    clears the timer.
    """
    outcome = _apply_state_update(
        _state_update(kind="mark_snoozed", id=notification_id, until=until.isoformat())
    )
    return outcome.matched_count > 0


def expire_due_snoozes(notifications: list[Notification]) -> list[Notification]:
    """Reconcile due/legacy snoozes in Rust and update the supplied rows."""
    from sase.core.time import get_timezone

    if not any(notification.snooze_until for notification in notifications):
        return []

    now = datetime.now(get_timezone())
    outcome = _apply_state_update(
        _state_update(kind="expire_snoozes", now=now.isoformat()),
        include_notifications=True,
    )
    expired_ids = set(outcome.expired_ids)
    if not expired_ids:
        return []

    rows_by_id = {n.id: n for n in outcome.notifications}
    expired = []
    for n in notifications:
        if n.id not in expired_ids:
            continue
        updated = rows_by_id.get(n.id)
        n.muted = updated.muted if updated is not None else False
        n.snooze_until = updated.snooze_until if updated is not None else None
        n.read = updated.read if updated is not None else False
        n.resurfaced_at = updated.resurfaced_at if updated is not None else None
        expired.append(n)
    return expired


def mark_all_read() -> int:
    """Mark all unread notifications as read. Returns count of newly marked."""
    outcome = _apply_state_update(_state_update(kind="mark_all_read"))
    return int(outcome.changed_count)


def mark_tab_read(tab_key: str) -> int:
    """Mark all unread notifications in one tab as read. Returns changed count."""
    outcome = _apply_state_update(_state_update(kind="mark_tab_read", tab_key=tab_key))
    return int(outcome.changed_count)


def _agent_key_from_mapping(data: dict[str, Any]) -> Any | None:
    cl_name = data.get("cl_name")
    if not cl_name:
        return None
    raw_suffix = data.get("raw_suffix")
    return _agent_key(
        cl_name=str(cl_name),
        raw_suffix=None if raw_suffix is None else str(raw_suffix),
    )


def dismiss_notifications_matching_agents(
    agent_keys: list[dict[str, Any] | Any],
) -> int:
    """Dismiss unread notifications that reference any supplied agent key."""
    keys = _normalize_agent_keys(agent_keys)
    if not keys:
        return 0

    outcome = _apply_state_update(
        _state_update(
            kind="dismiss_matching_agents",
            agents=tuple(keys),
        )
    )
    return int(outcome.changed_count)


def dismiss_agent_completion_notifications_matching_agents(
    agent_keys: list[dict[str, Any] | Any],
) -> int:
    """Dismiss unread completion notifications for any supplied agent key."""
    keys = _normalize_agent_keys(agent_keys)
    if not keys:
        return 0

    outcome = _apply_state_update(
        _state_update(
            kind="dismiss_agent_completions_matching_agents",
            agents=tuple(keys),
        )
    )
    return int(outcome.changed_count)


def ack_agent_completions(agent_keys: list[dict[str, Any] | Any]) -> Any:
    """Dismiss completion and settlement rows for ``agent_keys`` via Rust.

    Unlike
    :func:`dismiss_agent_completion_notifications_matching_agents` this
    returns the outcome: the ids the call newly dismissed and the store
    generation after the call. An empty key list is a no-op read of the
    current generation: no bump, empty ids.
    """
    from sase.core import notification_store_facade

    keys = _normalize_agent_keys(agent_keys)
    outcome = notification_store_facade.ack_agent_completions(
        _notifications_path(), keys
    )
    if outcome.dismissed_ids:
        _invalidate_load_cache()
    return outcome


def read_unread_completion_index() -> Any:
    """Read the lean unread completion index and its store generation.

    One row per live completion and settlement row, dismissed rows
    included, with the generation those rows were observed at.
    """
    from sase.core import notification_store_facade

    return notification_store_facade.read_unread_completion_index(_notifications_path())


def _normalize_agent_keys(agent_keys: list[dict[str, Any] | Any]) -> list[Any]:
    """Convert mapping-or-wire agent keys into Rust wire objects."""
    from sase.core import notification_store_wire

    keys: list[Any] = []
    for item in agent_keys:
        if isinstance(item, notification_store_wire.NotificationAgentKeyWire):
            keys.append(item)
            continue
        key = _agent_key_from_mapping(item)
        if key is not None:
            keys.append(key)
    return keys
