"""Project remote fleet attention inventory into the durable notification inbox.

Each remote request owns one row, keyed on its origin installation and request
id. Dismissal and read are local browsing state, never an answer to the remote
request: a user dismissal sticks for the revision it was made on, and a new
revision updates the same row and resurfaces it for renewed review. Only the
reconciler's own auto-dismissals are reversible within a revision.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import time
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sase.notification_gates.presentation import (
    GATE_CHIP_COLOR_ACTION_DATA_KEY,
    GATE_CHIP_GLYPH_ACTION_DATA_KEY,
    GATE_CHIP_LABEL_ACTION_DATA_KEY,
    GATE_PANEL_ACTION_DATA_KEY,
    GATE_PANEL_ICON_ACTION_DATA_KEY,
    GATE_TITLE_ACTION_DATA_KEY,
)
from sase.core.rust import require_rust_binding
from sase.notifications.models import Notification, normalize_notification_tags
from sase.notifications.store import load_notifications, reconcile_notification_rows

from .federation import (
    FEDERATION_IPC_SCHEMA_VERSION,
    build_federation_facade,
    load_federation_config,
)

REMOTE_ATTENTION_NOTIFICATION_ACTION = "RemoteAttention"
REMOTE_ATTENTION_NOTIFICATION_PANEL = "attention"
REMOTE_ATTENTION_BEADS_PANEL = "beads"
REMOTE_ATTENTION_NOTIFICATION_SENDER = "remote-attention"
REMOTE_ATTENTION_ENTRY_ACTION_DATA_KEY = "remote_attention_entry_json"
REMOTE_ATTENTION_ALIAS_ACTION_DATA_KEY = "remote_attention_alias"
REMOTE_ATTENTION_ORIGIN_ACTION_DATA_KEY = "remote_attention_origin_installation_id"
REMOTE_ATTENTION_REQUEST_ID_ACTION_DATA_KEY = "remote_attention_request_id"
REMOTE_ATTENTION_REVISION_ACTION_DATA_KEY = "remote_attention_revision"
REMOTE_ATTENTION_KIND_ACTION_DATA_KEY = "remote_attention_kind"
REMOTE_ATTENTION_AUTO_DISMISSED_ACTION_DATA_KEY = "remote_attention_auto_dismissed"
REMOTE_ATTENTION_SEMANTIC_DIGEST_ACTION_DATA_KEY = "remote_attention_semantic_digest"
REMOTE_ATTENTION_SOURCE_ACTION_ACTION_DATA_KEY = "remote_attention_source_action"

_FLEET_SCHEMA_VERSION = 1
_INBOX_PAGE_LIMIT = 100

# Inventory-entry payload keys that change on every poll without carrying new
# reviewable content. `observed_at_unix` is stamped locally per poll in
# `_coerce_pending_entry`; the remote-attention modal uses it only for a
# display-only age label (and as a fetch hint), so a slightly stale value is
# acceptable. The rest of the entry payload (kind, title, summary, options,
# revision, ...) was inspected and carries no other per-poll noise such as
# cache ages — if the remote schema gains one, add its key here.
_VOLATILE_REMOTE_ATTENTION_ENTRY_KEYS = frozenset({"observed_at_unix"})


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


@dataclass(frozen=True)
class _InventoryEntry:
    alias: str
    origin_installation_id: str
    request_id: str
    revision: str
    entry: dict[str, Any]
    observed_at_unix: float | None
    context: dict[str, Any] | None = None

    @property
    def base_key(self) -> tuple[str, str]:
        return (self.origin_installation_id, self.request_id)

    @property
    def identity(self) -> tuple[str, str, str]:
        return (self.origin_installation_id, self.request_id, self.revision)

    @property
    def dedup_key(self) -> str:
        return _dedup_key(
            origin_installation_id=self.origin_installation_id,
            request_id=self.request_id,
        )


@dataclass(frozen=True)
class _CoveredHost:
    alias: str
    origin_installation_id: str | None
    can_settle_absences: bool


@dataclass(frozen=True)
class _InboxPolicy:
    suppress: bool
    panel: str
    semantic_digest: str | None = None
    source_action: str | None = None


def fetch_remote_attention_inventory(
    *,
    cache_only: bool = False,
    timeout_seconds: float | None = None,
    limit: int = _INBOX_PAGE_LIMIT,
    cursor: str | None = None,
) -> dict[str, Any]:
    """Fetch every authorized pending remote attention request.

    Unlike the row-scoped attention fetch, this call is intentionally
    independent of followed logical keys. With no configured machines the
    federation facade stays disabled and no worker is started.
    """
    config = load_federation_config()
    if not config.enabled:
        return {
            "schema_version": FEDERATION_IPC_SCHEMA_VERSION,
            "operation": "attention_inventory",
            "disabled": True,
            "hosts": [],
        }
    request: dict[str, Any] = {
        "schema_version": _FLEET_SCHEMA_VERSION,
        "limit": int(limit),
    }
    if cursor:
        request["cursor"] = cursor
    return build_federation_facade(config).attention_inventory_sync(
        request,
        cache_only=cache_only,
        timeout_seconds=timeout_seconds or config.worker.request_timeout_seconds,
    )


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
    entries, covered_hosts = _inventory_entries(response)
    if not entries and not covered_hosts:
        return _AttentionInboxReconcileOutcome()

    now = time.time() if now_unix is None else now_unix
    policies = _inbox_policies(entries)
    retained: list[tuple[_InventoryEntry, _InboxPolicy]] = []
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


def _snapshot_local_bead_coverage() -> tuple[tuple[str, ...], bool]:
    """Return enabled local project ids plus whether the inventory read succeeded.

    Uses the same enabled, non-home, non-system policy as bead-gate chops.
    A failed list cannot hide unique remote work. A missing bead store does
    not prove coverage for that project.
    """
    try:
        from sase.bead.store_locator import canonical_beads_dir_for_project
        from sase.core.paths import sase_projects_dir
        from sase.core.project_lifecycle_facade import list_project_records

        records = list(
            list_project_records(
                sase_projects_dir(),
                "all",
                include_home=False,
                projects_only=True,
            )
        )
    except Exception:  # noqa: BLE001 - incomplete inventory cannot suppress.
        return (), False
    ids: list[str] = []
    for record in records:
        if (
            not record.is_project
            or record.state != "enabled"
            or record.system_managed
            or record.project_name == "home"
        ):
            continue
        try:
            beads_dir = canonical_beads_dir_for_project(record.project_name)
        except Exception:  # noqa: BLE001 - missing store does not prove coverage.
            continue
        if beads_dir is None:
            continue
        ids.append(record.project_name)
    return tuple(ids), True


def _inbox_policies(entries: list[_InventoryEntry]) -> list[_InboxPolicy]:
    if not entries:
        return []
    fallback = [
        _InboxPolicy(suppress=False, panel=REMOTE_ATTENTION_NOTIFICATION_PANEL)
        for _ in entries
    ]
    local_ids, inventory_complete = _snapshot_local_bead_coverage()
    items = []
    for entry in entries:
        items.append(
            {
                "origin_installation_id": entry.origin_installation_id,
                "request_id": entry.request_id,
                "raw_revision": _raw_revision_int(entry.revision),
                "context": entry.context,
            }
        )
    try:
        binding = require_rust_binding("fleet_decide_attention_inbox_policies")
        raw_decisions = binding(
            {
                "schema_version": 1,
                "local_project_ids": list(local_ids),
                "inventory_complete": inventory_complete,
                "items": items,
            }
        )
    except Exception:  # noqa: BLE001 - keep unique remote work visible.
        return fallback
    if not isinstance(raw_decisions, list) or len(raw_decisions) != len(entries):
        return fallback
    decisions: list[_InboxPolicy] = []
    for raw in raw_decisions:
        if not isinstance(raw, Mapping):
            return fallback
        panel = _string(raw.get("panel")) or REMOTE_ATTENTION_NOTIFICATION_PANEL
        digest = raw.get("semantic_digest")
        source = raw.get("source_action")
        decisions.append(
            _InboxPolicy(
                suppress=bool(raw.get("suppress")),
                panel=panel,
                semantic_digest=_string(digest) or None,
                source_action=_string(source) or None,
            )
        )
    return decisions


def _attention_contexts_by_identity(
    host: Mapping[str, Any],
) -> dict[tuple[str, str, str], dict[str, Any]]:
    companion = host.get("attention_contexts")
    if not isinstance(companion, Mapping):
        return {}
    items = companion.get("items")
    if not isinstance(items, list):
        return {}
    index: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, Mapping):
            continue
        if _string(item.get("outcome")) != "available":
            continue
        context = item.get("context")
        if not isinstance(context, Mapping):
            continue
        request_key = item.get("request_key")
        if not isinstance(request_key, Mapping):
            request_key = context.get("request_key")
        if not isinstance(request_key, Mapping):
            continue
        origin = _string(request_key.get("origin_installation_id"))
        request_id = _string(request_key.get("request_id"))
        revision = _revision_string(item.get("raw_revision"))
        if not revision:
            revision = _revision_string(context.get("raw_revision"))
        if not origin or not request_id or not revision:
            continue
        index[(origin, request_id, revision)] = dict(context)
    return index


def _raw_revision_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError:
        return 0
    return parsed if parsed >= 0 else 0


def remote_attention_from_notification(
    notification: Notification,
) -> tuple[str, dict[str, Any]] | None:
    """Decode the modal payload carried by a remote-attention notification."""
    if notification.action != REMOTE_ATTENTION_NOTIFICATION_ACTION:
        return None
    data = notification.action_data or {}
    alias = data.get(REMOTE_ATTENTION_ALIAS_ACTION_DATA_KEY)
    raw_entry = data.get(REMOTE_ATTENTION_ENTRY_ACTION_DATA_KEY)
    if not alias or not raw_entry:
        return None
    try:
        entry = json.loads(raw_entry)
    except json.JSONDecodeError:
        return None
    if not isinstance(entry, dict):
        return None
    return alias, entry


def _inventory_entries(
    response: Mapping[str, Any],
) -> tuple[list[_InventoryEntry], list[_CoveredHost]]:
    entries: list[_InventoryEntry] = []
    covered_hosts: list[_CoveredHost] = []
    hosts = response.get("hosts")
    if not isinstance(hosts, Iterable) or isinstance(hosts, (str, bytes, bytearray)):
        return entries, covered_hosts
    for host in hosts:
        if not isinstance(host, Mapping):
            continue
        alias = _string(host.get("alias")) or "remote"
        host_origin = _string(host.get("installation_id")) or _string(
            host.get("origin_installation_id")
        )
        if isinstance(host.get("error"), Mapping):
            continue
        payload = host.get("payload")
        if not isinstance(payload, Mapping):
            continue
        page = payload.get("page")
        raw_entries = None
        if isinstance(page, Mapping):
            raw_entries = page.get("entries")
        if raw_entries is None:
            raw_entries = payload.get("entries")
        if not isinstance(raw_entries, list):
            continue
        covered_hosts.append(
            _CoveredHost(
                alias=alias,
                origin_installation_id=host_origin,
                can_settle_absences=_payload_is_fresh_complete(payload, host),
            )
        )
        observed = _float(payload.get("observed_at_unix"))
        if observed is None:
            observed = _float(response.get("observed_at_unix"))
        contexts = _attention_contexts_by_identity(host)
        for raw in raw_entries:
            entry = _coerce_pending_entry(
                raw,
                alias=alias,
                host_origin_installation_id=host_origin,
                observed_at_unix=observed,
                contexts=contexts,
            )
            if entry is not None:
                entries.append(entry)
    return entries, covered_hosts


def _coerce_pending_entry(
    raw: object,
    *,
    alias: str,
    host_origin_installation_id: str | None,
    observed_at_unix: float | None,
    contexts: Mapping[tuple[str, str, str], dict[str, Any]] | None = None,
) -> _InventoryEntry | None:
    if not isinstance(raw, Mapping):
        return None
    if raw.get("state") != "pending":
        return None
    request_key = raw.get("request_key")
    if not isinstance(request_key, Mapping):
        return None
    request_id = _string(request_key.get("request_id"))
    if not request_id:
        return None
    origin = _string(request_key.get("origin_installation_id"))
    if not origin:
        origin = host_origin_installation_id or alias
    revision = _revision_string(raw.get("revision"))
    if not revision:
        return None
    entry = copy.deepcopy(dict(raw))
    entry.setdefault("observed_at_unix", observed_at_unix)
    identity = (origin, request_id, revision)
    context = None if contexts is None else contexts.get(identity)
    return _InventoryEntry(
        alias=alias,
        origin_installation_id=origin,
        request_id=request_id,
        revision=revision,
        entry=entry,
        observed_at_unix=observed_at_unix,
        context=context,
    )


def project_remote_attention_notification(
    entry: _InventoryEntry,
    *,
    now_unix: float,
    panel: str = REMOTE_ATTENTION_NOTIFICATION_PANEL,
    semantic_digest: str | None = None,
    source_action: str | None = None,
) -> Notification:
    """Project one remote inventory entry into the durable notification shape.

    Direct-toast and inbox paths share this adapter so identity, panel, notes,
    tags, and the stable request key stay aligned. Semantic provenance is
    stored beside the raw entry/revision used to answer the owner.
    """
    kind = _string(entry.entry.get("kind")) or "gate"
    title = _string(entry.entry.get("title")) or (
        "Remote question" if kind == "question" else "Remote gate"
    )
    summary = _string(entry.entry.get("summary"))
    timestamp = _iso_from_unix(entry.observed_at_unix or now_unix)
    notes = [f"{entry.alias}: {title}"]
    if summary:
        notes.append(summary)
    if kind == "question":
        notes.append("Remote question awaiting your answer")
    else:
        notes.append("Remote gate awaiting your decision")
    declared_panel = panel or REMOTE_ATTENTION_NOTIFICATION_PANEL
    action_data = {
        GATE_PANEL_ACTION_DATA_KEY: declared_panel,
        GATE_PANEL_ICON_ACTION_DATA_KEY: (
            "◈" if declared_panel == REMOTE_ATTENTION_BEADS_PANEL else "!"
        ),
        GATE_CHIP_GLYPH_ACTION_DATA_KEY: "?",
        GATE_CHIP_LABEL_ACTION_DATA_KEY: entry.alias,
        GATE_CHIP_COLOR_ACTION_DATA_KEY: "#87D7FF",
        GATE_TITLE_ACTION_DATA_KEY: title,
        REMOTE_ATTENTION_ALIAS_ACTION_DATA_KEY: entry.alias,
        REMOTE_ATTENTION_ENTRY_ACTION_DATA_KEY: json.dumps(
            entry.entry,
            sort_keys=True,
            separators=(",", ":"),
        ),
        REMOTE_ATTENTION_ORIGIN_ACTION_DATA_KEY: entry.origin_installation_id,
        REMOTE_ATTENTION_REQUEST_ID_ACTION_DATA_KEY: entry.request_id,
        REMOTE_ATTENTION_REVISION_ACTION_DATA_KEY: entry.revision,
        REMOTE_ATTENTION_KIND_ACTION_DATA_KEY: kind,
    }
    if semantic_digest:
        action_data[REMOTE_ATTENTION_SEMANTIC_DIGEST_ACTION_DATA_KEY] = semantic_digest
    if source_action:
        action_data[REMOTE_ATTENTION_SOURCE_ACTION_ACTION_DATA_KEY] = source_action
    return Notification(
        id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"sase:{entry.dedup_key}")),
        timestamp=timestamp,
        sender=REMOTE_ATTENTION_NOTIFICATION_SENDER,
        icon="?" if kind == "question" else "!",
        color="#87D7FF",
        notes=notes,
        tags=normalize_notification_tags(("attention", entry.alias, kind)),
        action=REMOTE_ATTENTION_NOTIFICATION_ACTION,
        action_data=action_data,
        read=False,
        dismissed=False,
        silent=False,
        dedup_key=entry.dedup_key,
    )


@dataclass(frozen=True)
class FollowedAttentionCandidate:
    """One followed remote-attention row awaiting a direct-toast decision.

    ``entry`` is the raw remote entry wire exactly as received (never mutated
    here, so strict owner parsers keep accepting it); ``context`` is the
    separately validated attention-context companion for the same
    origin/request/revision, or ``None`` for legacy rows.
    """

    alias: str
    origin_installation_id: str | None
    entry: dict[str, Any]
    context: dict[str, Any] | None
    observed_at_unix: float | None


@dataclass(frozen=True)
class ProjectedFollowedAttention:
    """Inbox-shaped projection of one followed row plus its toast policy."""

    notification: Notification
    suppress: bool
    semantic_digest: str | None
    entry: dict[str, Any]


def project_followed_attention_notifications(
    candidates: Sequence[FollowedAttentionCandidate],
    *,
    now_unix: float | None = None,
) -> list[ProjectedFollowedAttention]:
    """Project followed rows through the same shape and policy as the inbox.

    The direct-toast path consumes this so identity, panel, source metadata,
    notes, tags, and the stable request key stay aligned with durable rows.
    Suppressed entries (locally covered bead echoes) project too; callers drop
    them before the notice ledger so uncovering the project can toast the
    still-pending row later. Candidates without request identity are skipped.
    """
    now = time.time() if now_unix is None else now_unix
    usable: list[tuple[FollowedAttentionCandidate, _InventoryEntry]] = []
    for candidate in candidates:
        entry = _candidate_inventory_entry(candidate)
        if entry is None:
            continue
        usable.append((candidate, entry))
    if not usable:
        return []
    policies = _inbox_policies([entry for _, entry in usable])
    projected: list[ProjectedFollowedAttention] = []
    for (_, entry), policy in zip(usable, policies, strict=True):
        projected.append(
            ProjectedFollowedAttention(
                notification=project_remote_attention_notification(
                    entry,
                    now_unix=now,
                    panel=policy.panel,
                    semantic_digest=policy.semantic_digest,
                    source_action=policy.source_action,
                ),
                suppress=policy.suppress,
                semantic_digest=policy.semantic_digest,
                # The ledger-bound copy must stay a valid fleet wire: the
                # Rust notice binding rejects unknown fields, so per-poll
                # volatile stamps never reach it. The notification above
                # already embedded the full entry (stamp included) for the
                # modal's age label.
                entry={
                    key: value
                    for key, value in entry.entry.items()
                    if key not in _VOLATILE_REMOTE_ATTENTION_ENTRY_KEYS
                },
            )
        )
    return projected


def _candidate_inventory_entry(
    candidate: FollowedAttentionCandidate,
) -> _InventoryEntry | None:
    """Build the inbox inventory entry for one followed-row candidate."""
    raw = candidate.entry
    if not isinstance(raw, Mapping):
        return None
    request_key = raw.get("request_key")
    request_id = (
        _string(request_key.get("request_id"))
        if isinstance(request_key, Mapping)
        else ""
    )
    if not request_id:
        return None
    origin = (
        _string(request_key.get("origin_installation_id"))
        if isinstance(request_key, Mapping)
        else ""
    )
    if not origin:
        origin = (_string(candidate.origin_installation_id) or candidate.alias).strip()
    if not origin:
        return None
    revision = _revision_string(raw.get("revision"))
    if not revision:
        return None
    entry = copy.deepcopy(dict(raw))
    if candidate.observed_at_unix is not None:
        entry.setdefault("observed_at_unix", candidate.observed_at_unix)
    context = (
        dict(candidate.context) if isinstance(candidate.context, Mapping) else None
    )
    return _InventoryEntry(
        alias=candidate.alias,
        origin_installation_id=origin,
        request_id=request_id,
        revision=revision,
        entry=entry,
        observed_at_unix=candidate.observed_at_unix,
        context=context,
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
        stable_key = _dedup_key(origin_installation_id=origin, request_id=request_id)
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
    removing :data:`_VOLATILE_REMOTE_ATTENTION_ENTRY_KEYS`; every other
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
            if key not in _VOLATILE_REMOTE_ATTENTION_ENTRY_KEYS
        }
        second_entry = {
            key: value
            for key, value in second_entry.items()
            if key not in _VOLATILE_REMOTE_ATTENTION_ENTRY_KEYS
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
    hosts: list[_CoveredHost],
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


def _payload_is_fresh_complete(
    payload: Mapping[str, Any],
    host: Mapping[str, Any],
) -> bool:
    if str(host.get("status") or "ok") != "ok":
        return False
    if bool(host.get("cached")):
        return False
    page = payload.get("page")
    if isinstance(page, Mapping):
        if bool(page.get("has_more")):
            return False
        if isinstance(page.get("next_cursor"), str) and page.get("next_cursor"):
            return False
    freshness = payload.get("freshness")
    if not isinstance(freshness, Mapping):
        return True
    if str(freshness.get("freshness") or "") != "fresh":
        return False
    return not bool(freshness.get("partial"))


def _dedup_key(
    *,
    origin_installation_id: str,
    request_id: str,
) -> str:
    return f"remote-attention:{origin_installation_id}:{request_id}"


def _string(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()


def _revision_string(value: object) -> str:
    if isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return value.strip()
    return ""


def _float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _iso_from_unix(value: float) -> str:
    return datetime.fromtimestamp(value, tz=UTC).isoformat()


__all__ = [
    "FollowedAttentionCandidate",
    "ProjectedFollowedAttention",
    "REMOTE_ATTENTION_ALIAS_ACTION_DATA_KEY",
    "REMOTE_ATTENTION_AUTO_DISMISSED_ACTION_DATA_KEY",
    "REMOTE_ATTENTION_BEADS_PANEL",
    "REMOTE_ATTENTION_ENTRY_ACTION_DATA_KEY",
    "REMOTE_ATTENTION_KIND_ACTION_DATA_KEY",
    "REMOTE_ATTENTION_NOTIFICATION_ACTION",
    "REMOTE_ATTENTION_NOTIFICATION_PANEL",
    "REMOTE_ATTENTION_NOTIFICATION_SENDER",
    "REMOTE_ATTENTION_ORIGIN_ACTION_DATA_KEY",
    "REMOTE_ATTENTION_REQUEST_ID_ACTION_DATA_KEY",
    "REMOTE_ATTENTION_REVISION_ACTION_DATA_KEY",
    "REMOTE_ATTENTION_SEMANTIC_DIGEST_ACTION_DATA_KEY",
    "REMOTE_ATTENTION_SOURCE_ACTION_ACTION_DATA_KEY",
    "fetch_remote_attention_inventory",
    "project_followed_attention_notifications",
    "project_remote_attention_notification",
    "reconcile_remote_attention_inbox",
    "remote_attention_from_notification",
]
