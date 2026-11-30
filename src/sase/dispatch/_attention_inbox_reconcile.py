"""Reconcile durable notification rows against one remote attention inventory."""

from __future__ import annotations

import dataclasses
import json
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sase.dispatch._attention_inbox_inventory import inbox_policies, inventory_entries
from sase.dispatch._attention_inbox_project import project_remote_attention_notification
from sase.dispatch._attention_inbox_shared import (
    REMOTE_ATTENTION_ALIAS_ACTION_DATA_KEY,
    REMOTE_ATTENTION_AUTO_DISMISSED_ACTION_DATA_KEY,
    REMOTE_ATTENTION_ENTRY_ACTION_DATA_KEY,
    REMOTE_ATTENTION_NOTIFICATION_SENDER,
    REMOTE_ATTENTION_ORIGIN_ACTION_DATA_KEY,
    REMOTE_ATTENTION_REQUEST_ID_ACTION_DATA_KEY,
    REMOTE_ATTENTION_REVISION_ACTION_DATA_KEY,
    REMOTE_ATTENTION_SEMANTIC_DIGEST_ACTION_DATA_KEY,
    VOLATILE_REMOTE_ATTENTION_ENTRY_KEYS,
    CoveredHost,
    InboxPolicy,
    InventoryEntry,
    remote_attention_dedup_key,
)
from sase.notifications.models import Notification
from sase.notifications.store import load_notifications, reconcile_notification_rows


@dataclass(frozen=True)
class _AttentionInboxReconcileOutcome:
    """Mutation summary for one remote attention inventory reconciliation."""

    pending: int = 0
    created: int = 0
    updated: int = 0
    dismissed: int = 0

    @property
    def changed(self) -> bool:
        return bool(self.created or self.updated or self.dismissed)


def reconcile_remote_attention_inbox(
    response: Mapping[str, Any],
    *,
    now_unix: float | None = None,
) -> _AttentionInboxReconcileOutcome:
    """Make durable notification rows match one global attention inventory.

    One row per (origin, request_id). Dismissal and read are local browsing
    state, never an answer to the remote request. A same-revision re-poll
    never resurfaces a user-dismissed row and writes nothing when nothing
    changed; a new revision updates the one row and resurfaces it, unread,
    for renewed review. Rows the reconciler auto-dismissed itself (marked
    with REMOTE_ATTENTION_AUTO_DISMISSED_ACTION_DATA_KEY) also come back when
    their revision is reported pending again.

    Rows written before the stable key (one per revision) migrate on the
    first pass that sees their request pending: they are auto-dismissed with
    the reversible marker, and the new row inherits the browsing state of
    the legacy row with the same revision, so a user dismissal survives.
    """
    entries, covered_hosts = inventory_entries(response)
    if not entries and not covered_hosts:
        return _AttentionInboxReconcileOutcome()

    now = time.time() if now_unix is None else now_unix
    policies = inbox_policies(entries)
    retained: list[tuple[InventoryEntry, InboxPolicy]] = []
    suppressed_dedup_keys: set[str] = set()
    for entry, policy in zip(entries, policies, strict=True):
        if policy.suppress:
            suppressed_dedup_keys.add(entry.dedup_key)
            continue
        retained.append((entry, policy))
    rows = [
        row
        for row in load_notifications(include_dismissed=True)
        if row.sender == REMOTE_ATTENTION_NOTIFICATION_SENDER
    ]
    rows_by_dedup = {row.dedup_key: row for row in rows if row.dedup_key}
    legacy_rows = _legacy_rows_by_identity(rows)
    # Delta write: only rows this call created, refreshed, or auto-dismissed
    # are handed to the field-scoped core write. Rows absent from its input
    # are untouched, so every other row (including completion notifications
    # another writer dismissed between our load and write) survives with its
    # on-disk state. `_refresh_existing_notification` below is change
    # detection only; the core re-applies the same owned-field semantics
    # against the freshly re-read on-disk row under the store lock.
    changed_rows: list[Notification] = []
    pending_dedup_keys = {entry.dedup_key for entry in entries}
    pending_base_keys = {entry.base_key for entry in entries}
    pending_retain_keys = {entry.dedup_key for entry, _ in retained}

    for entry, policy in retained:
        notification = project_remote_attention_notification(
            entry,
            now_unix=now,
            panel=policy.panel,
            semantic_digest=policy.semantic_digest,
            source_action=policy.source_action,
        )
        existing = rows_by_dedup.get(entry.dedup_key)
        if existing is None:
            notification = _inherit_legacy_browsing_state(
                notification, legacy_rows.get(entry.identity, ())
            )
            changed_rows.append(notification)
            rows_by_dedup[entry.dedup_key] = notification
            continue
        refreshed = _refresh_existing_notification(existing, notification)
        if refreshed != existing:
            if _differs_only_in_volatile_entry_fields(existing, refreshed):
                continue
            changed_rows.append(refreshed)
            rows_by_dedup[entry.dedup_key] = refreshed

    for row in rows:
        current = rows_by_dedup.get(row.dedup_key, row) if row.dedup_key else row
        if current.dedup_key in pending_retain_keys:
            continue
        if current.dedup_key in suppressed_dedup_keys:
            if not current.dismissed:
                auto_dismissed = dataclasses.replace(
                    current,
                    dismissed=True,
                    action_data=_with_auto_dismissed_marker(current),
                )
                changed_rows.append(auto_dismissed)
                if current.dedup_key:
                    rows_by_dedup[current.dedup_key] = auto_dismissed
            continue
        if current.dedup_key in pending_dedup_keys:
            continue
        row_identity = _notification_identity(current)
        if row_identity is None:
            continue
        origin, request_id, _revision = row_identity
        if (origin, request_id) in pending_base_keys:
            # Legacy migration: a stable-keyed row for a pending request is
            # in `pending_dedup_keys`, so only per-revision rows written
            # before the stable key reach here. Fold each into the stable
            # row by auto-dismissing it once; dismissed legacy rows are
            # never written again and age out through compaction. Delete
            # this branch and `_legacy_rows_by_identity` once no host can
            # still hold an undismissed per-revision row.
            if not current.dismissed:
                auto_dismissed = dataclasses.replace(
                    current,
                    dismissed=True,
                    action_data=_with_auto_dismissed_marker(current),
                )
                changed_rows.append(auto_dismissed)
                if current.dedup_key:
                    rows_by_dedup[current.dedup_key] = auto_dismissed
            continue
        if _covered_by_settling_host(current, covered_hosts):
            if not current.dismissed:
                auto_dismissed = dataclasses.replace(
                    current,
                    dismissed=True,
                    action_data=_with_auto_dismissed_marker(current),
                )
                changed_rows.append(auto_dismissed)
                if current.dedup_key:
                    rows_by_dedup[current.dedup_key] = auto_dismissed

    if not changed_rows:
        return _AttentionInboxReconcileOutcome(pending=len(entries))
    # Atomic field-scoped write: Rust re-reads the store under its exclusive
    # lock and refreshes only these rows' owned fields, so a dismissal
    # committed between our load above and this write survives. The counts
    # below are authoritative — a row we refreshed but a concurrent writer
    # already settled may come back as untouched rather than updated.
    core_outcome = reconcile_notification_rows(
        changed_rows,
        reversible_dismiss_marker_key=REMOTE_ATTENTION_AUTO_DISMISSED_ACTION_DATA_KEY,
        resurface_on_change_key=REMOTE_ATTENTION_REVISION_ACTION_DATA_KEY,
        semantic_change_key=REMOTE_ATTENTION_SEMANTIC_DIGEST_ACTION_DATA_KEY,
        legacy_entry_key=REMOTE_ATTENTION_ENTRY_ACTION_DATA_KEY,
    )
    return _AttentionInboxReconcileOutcome(
        pending=len(entries),
        created=core_outcome.created,
        # A resurface is an update from this caller's perspective; folding it
        # in keeps `changed` semantics unchanged for the TUI caller.
        updated=core_outcome.updated + core_outcome.resurfaced,
        dismissed=core_outcome.dismissed,
    )


def _refresh_existing_notification(
    existing: Notification,
    incoming: Notification,
) -> Notification:
    """Refresh remote-derived fields, preserving local browsing state.

    The reconciler owns only icon, color, notes, tags, action, action_data
    (from ``incoming``, which carries no auto-dismiss marker), and
    ``silent=False``. A new revision resurfaces the row: it becomes unread
    and undismissed, with ``resurfaced_at`` set to the poll's observation
    time so it sorts and announces as new activity. Within one revision
    ``read``/``dismissed`` stay local: a user dismissal of a still-pending
    row sticks. Only a row the reconciler itself auto-dismissed (marked with
    REMOTE_ATTENTION_AUTO_DISMISSED_ACTION_DATA_KEY) resurfaces when that same
    revision comes back pending; the marker drops because action_data comes
    from ``incoming``. Dismissed rows without the marker (including legacy
    auto-dismissals predating the marker) count as user-dismissed — the safe
    direction, since settled requests do not un-settle. ``muted`` and
    ``snooze_until`` are preserved as today.
    """
    existing_data = existing.action_data or {}
    incoming_data = incoming.action_data or {}
    if existing_data.get(REMOTE_ATTENTION_REVISION_ACTION_DATA_KEY) != (
        incoming_data.get(REMOTE_ATTENTION_REVISION_ACTION_DATA_KEY)
    ):
        return dataclasses.replace(
            existing,
            icon=incoming.icon,
            color=incoming.color,
            notes=incoming.notes,
            tags=incoming.tags,
            action=incoming.action,
            action_data=incoming.action_data,
            read=False,
            dismissed=False,
            silent=False,
            resurfaced_at=incoming.timestamp,
        )
    if existing.dismissed and (
        existing_data.get(REMOTE_ATTENTION_AUTO_DISMISSED_ACTION_DATA_KEY) == "true"
    ):
        return dataclasses.replace(
            existing,
            icon=incoming.icon,
            color=incoming.color,
            notes=incoming.notes,
            tags=incoming.tags,
            action=incoming.action,
            action_data=incoming.action_data,
            read=False,
            dismissed=False,
            silent=False,
        )
    return dataclasses.replace(
        existing,
        icon=incoming.icon,
        color=incoming.color,
        notes=incoming.notes,
        tags=incoming.tags,
        action=incoming.action,
        action_data=incoming.action_data,
        read=existing.read,
        dismissed=existing.dismissed,
        silent=False,
    )


def _legacy_rows_by_identity(
    rows: Iterable[Notification],
) -> dict[tuple[str, str, str], list[Notification]]:
    """Index per-revision rows written before the stable request key."""
    legacy: dict[tuple[str, str, str], list[Notification]] = {}
    for row in rows:
        identity = _notification_identity(row)
        if identity is None:
            continue
        origin, request_id, _revision = identity
        stable_key = remote_attention_dedup_key(
            origin_installation_id=origin, request_id=request_id
        )
        if row.dedup_key == stable_key:
            continue
        legacy.setdefault(identity, []).append(row)
    return legacy


def _inherit_legacy_browsing_state(
    notification: Notification,
    legacy_rows: Iterable[Notification],
) -> Notification:
    """Carry a same-revision legacy row's local browsing state to a new row.

    Rows the reconciler auto-dismissed itself would resurface for a pending
    revision anyway, so they contribute nothing. Any other legacy row of the
    same revision passes on its read, mute, snooze, and send time, and a
    user dismissal on any of them keeps the new row dismissed.
    """
    candidates = [row for row in legacy_rows if not _has_auto_dismissed_marker(row)]
    if not candidates:
        return notification
    source = next((row for row in candidates if row.dismissed), candidates[0])
    return dataclasses.replace(
        notification,
        timestamp=source.timestamp,
        resurfaced_at=source.resurfaced_at,
        read=any(row.read for row in candidates),
        dismissed=source.dismissed,
        muted=source.muted,
        snooze_until=source.snooze_until,
    )


def _has_auto_dismissed_marker(row: Notification) -> bool:
    data = row.action_data or {}
    return data.get(REMOTE_ATTENTION_AUTO_DISMISSED_ACTION_DATA_KEY) == "true"


def _with_auto_dismissed_marker(row: Notification) -> dict[str, Any]:
    return {
        **(row.action_data or {}),
        REMOTE_ATTENTION_AUTO_DISMISSED_ACTION_DATA_KEY: "true",
    }


def _differs_only_in_volatile_entry_fields(
    existing: Notification,
    refreshed: Notification,
) -> bool:
    """Check whether a refresh changed only per-poll volatile entry fields.

    Compares the decoded ``remote_attention_entry_json`` payloads after
    removing :data:`VOLATILE_REMOTE_ATTENTION_ENTRY_KEYS`; every other
    notification field must already match. Callers keep ``existing`` untouched
    (not written, not counted) when this returns True.
    """
    if dataclasses.replace(existing, action_data={}) != dataclasses.replace(
        refreshed, action_data={}
    ):
        return False
    existing_data = existing.action_data or {}
    refreshed_data = refreshed.action_data or {}
    if set(existing_data) != set(refreshed_data):
        return False
    for key, existing_value in existing_data.items():
        refreshed_value = refreshed_data[key]
        if key == REMOTE_ATTENTION_ENTRY_ACTION_DATA_KEY:
            if not _entry_json_equal_ignoring_volatile(existing_value, refreshed_value):
                return False
        elif existing_value != refreshed_value:
            return False
    return True


def _entry_json_equal_ignoring_volatile(first: object, second: object) -> bool:
    if not isinstance(first, str) or not isinstance(second, str):
        return first == second
    try:
        first_entry = json.loads(first)
        second_entry = json.loads(second)
    except json.JSONDecodeError:
        return first == second
    if isinstance(first_entry, dict) and isinstance(second_entry, dict):
        first_entry = {
            key: value
            for key, value in first_entry.items()
            if key not in VOLATILE_REMOTE_ATTENTION_ENTRY_KEYS
        }
        second_entry = {
            key: value
            for key, value in second_entry.items()
            if key not in VOLATILE_REMOTE_ATTENTION_ENTRY_KEYS
        }
    return first_entry == second_entry


def _notification_identity(
    notification: Notification,
) -> tuple[str, str, str] | None:
    data = notification.action_data or {}
    origin = data.get(REMOTE_ATTENTION_ORIGIN_ACTION_DATA_KEY)
    request_id = data.get(REMOTE_ATTENTION_REQUEST_ID_ACTION_DATA_KEY)
    revision = data.get(REMOTE_ATTENTION_REVISION_ACTION_DATA_KEY)
    if not origin or not request_id or not revision:
        return None
    return origin, request_id, revision


def _covered_by_settling_host(
    notification: Notification,
    hosts: list[CoveredHost],
) -> bool:
    data = notification.action_data or {}
    row_origin = data.get(REMOTE_ATTENTION_ORIGIN_ACTION_DATA_KEY)
    row_alias = data.get(REMOTE_ATTENTION_ALIAS_ACTION_DATA_KEY)
    for host in hosts:
        if not host.can_settle_absences:
            continue
        if host.origin_installation_id and row_origin == host.origin_installation_id:
            return True
        if not host.origin_installation_id and row_alias == host.alias:
            return True
    return False
