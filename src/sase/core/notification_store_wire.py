"""Wire records for the Rust notification-store facade."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from sase.core.patch_metadata import canonicalize_patch_metadata
from sase.core.wire import known_field_kwargs
from sase.notifications.models import Notification, NotificationPlusOne

NOTIFICATION_STORE_WIRE_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class _NotificationCountsWire:
    priority: int = 0
    errors: int = 0
    rest: int = 0
    muted: int = 0


@dataclass(frozen=True)
class _NotificationTabWire:
    """One notification-panel tab with its single-valued membership count."""

    key: str
    kind: str
    count: int = 0
    oldest_activity_at: str | None = None
    next_wake_at: str | None = None
    color: str | None = None
    icon: str | None = None


@dataclass(frozen=True)
class NotificationTabClassificationWire:
    """Ordered tabs plus the tab key owning each classified notification."""

    schema_version: int
    tabs: list[_NotificationTabWire] = field(default_factory=list)
    row_tab_keys: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class NotificationSoundWire:
    """How an arrival is announced: ``bell``, ``none``, or a ``file`` at ``path``."""

    kind: str
    path: str | None = None


@dataclass(frozen=True)
class NotificationDeliveryWire:
    """The resolved delivery of one notification, plus the rules that decided it.

    ``toast_rule``, ``sound_rule``, and ``telegram_rule`` name the deciding
    rule (its ``name``, else ``rule[<index>]``) and are ``None`` when the
    built-in default applied. ``telegram`` permits Telegram delivery but never
    bypasses the transport's own eligibility checks.
    """

    schema_version: int
    toast: bool
    sound: NotificationSoundWire
    toast_rule: str | None = None
    sound_rule: str | None = None
    telegram: bool = True
    telegram_rule: str | None = None


@dataclass(frozen=True)
class _NotificationStoreStatsWire:
    total_lines: int = 0
    blank_lines: int = 0
    invalid_json_lines: int = 0
    invalid_record_lines: int = 0
    loaded_rows: int = 0
    dismissed_filtered: int = 0


@dataclass(frozen=True)
class NotificationStoreSnapshotWire:
    schema_version: int
    notifications: list[Notification] = field(default_factory=list)
    counts: _NotificationCountsWire = field(default_factory=_NotificationCountsWire)
    tabs: list[_NotificationTabWire] = field(default_factory=list)
    expired_ids: list[str] = field(default_factory=list)
    next_snooze_deadline: str | None = None
    stats: _NotificationStoreStatsWire = field(
        default_factory=_NotificationStoreStatsWire
    )
    generation: int = 0


@dataclass(frozen=True)
class NotificationUpdateOutcomeWire:
    schema_version: int
    matched_count: int = 0
    changed_count: int = 0
    appended_count: int = 0
    rewritten: bool = False
    notifications: list[Notification] = field(default_factory=list)
    counts: _NotificationCountsWire = field(default_factory=_NotificationCountsWire)
    expired_ids: list[str] = field(default_factory=list)
    next_snooze_deadline: str | None = None
    stats: _NotificationStoreStatsWire = field(
        default_factory=_NotificationStoreStatsWire
    )


@dataclass(frozen=True)
class NotificationAgentKeyWire:
    cl_name: str
    raw_suffix: str | None = None


@dataclass(frozen=True)
class NotificationStateUpdateWire:
    """Tagged update record accepted by ``apply_notification_state_update``."""

    kind: str
    id: str | None = None
    ids: tuple[str, ...] = ()
    muted: bool | None = None
    until: str | None = None
    now: str | None = None
    agents: tuple[NotificationAgentKeyWire, ...] = ()
    notifications: tuple[Notification, ...] = ()
    tab_key: str | None = None


@dataclass(frozen=True)
class NotificationPlusOneRequestWire:
    """Request accepted by ``append_notification_plus_one``: id or dedup key."""

    timestamp: str
    sender: str
    note: str
    id: str | None = None
    dedup_key: str | None = None
    plus_one_dismissed: bool = False
    coalesce_window_seconds: int | None = None


@dataclass(frozen=True)
class NotificationAppendRequestWire:
    """Append a row with optional sidecar storage for oversized values."""

    notification: Notification
    externalize_limit_bytes: int | None = None


@dataclass(frozen=True)
class NotificationCompactionRequestWire:
    """Run compaction and optionally externalize existing oversized values."""

    externalize_limit_bytes: int | None = None


@dataclass(frozen=True)
class NotificationCompactionOutcomeWire:
    schema_version: int
    archived_count: int = 0
    externalized_count: int = 0
    broken_files_dropped: int = 0
    sidecars_deleted: int = 0
    rewritten: bool = False


@dataclass(frozen=True)
class NotificationPlusOneOutcomeWire:
    schema_version: int
    action: str  # "applied" | "coalesced" | "skipped_dismissed" | "no_match"
    id: str | None = None
    plus_one_count: int = 0
    plus_ones_dropped: int = 0
    notification: Notification | None = None


@dataclass(frozen=True)
class NotificationUpsertRequestWire:
    """Create a fully minted row, or +1 the newest matching ``dedup_key`` row."""

    notification: Notification
    plus_one_note: str | None = None
    plus_one_timestamp: str | None = None
    supersedes: str | None = None
    plus_one_dismissed: bool = False
    coalesce_window_seconds: int | None = None
    externalize_limit_bytes: int | None = None


@dataclass(frozen=True)
class NotificationUpsertOutcomeWire:
    schema_version: int
    action: str  # "created" | "plus_oned" | "coalesced" | "skipped_dismissed"
    id: str | None = None
    plus_one_count: int = 0
    plus_ones_dropped: int = 0
    superseded_ids: list[str] = field(default_factory=list)
    notification: Notification | None = None


@dataclass(frozen=True)
class NotificationReconcileRequestWire:
    """Field-scoped reconcile write accepted by ``reconcile_notification_rows``."""

    notifications: tuple[Notification, ...] = ()
    reversible_dismiss_marker_key: str | None = None
    resurface_on_change_key: str | None = None
    semantic_change_key: str | None = None
    legacy_entry_key: str | None = None
    refresh_files: bool = False
    externalize_limit_bytes: int | None = None


@dataclass(frozen=True)
class NotificationReconcileOutcomeWire:
    schema_version: int
    created: int = 0
    updated: int = 0
    dismissed: int = 0
    resurfaced: int = 0

    @property
    def changed(self) -> bool:
        return bool(self.created or self.updated or self.dismissed or self.resurfaced)


@dataclass(frozen=True)
class NotificationAckOutcomeWire:
    """Ids one ``ack_agent_completions`` call newly dismissed, plus the
    store generation after the call."""

    schema_version: int
    dismissed_ids: list[str] = field(default_factory=list)
    generation: int = 0


@dataclass(frozen=True)
class UnreadCompletionIndexRowWire:
    """One live completion or settlement row in the lean unread index."""

    id: str
    cl_name: str
    raw_suffix: str | None = None
    read: bool = False
    dismissed: bool = False


@dataclass(frozen=True)
class UnreadCompletionIndexWire:
    """Lean unread index: the store generation plus one row per live
    completion and settlement row, dismissed rows included."""

    schema_version: int
    generation: int = 0
    rows: list[UnreadCompletionIndexRowWire] = field(default_factory=list)


def notification_store_wire_to_json_dict(record: Any) -> Any:
    """Project notification wire records to the dict shape expected by Rust."""
    if isinstance(record, (list, tuple)):
        return [notification_store_wire_to_json_dict(item) for item in record]
    if isinstance(record, dict):
        return {k: notification_store_wire_to_json_dict(v) for k, v in record.items()}
    if isinstance(record, Notification):
        notification_payload = asdict(record)
        if not notification_payload.get("plus_ones"):
            notification_payload.pop("plus_ones", None)
        if not notification_payload.get("plus_ones_dropped"):
            notification_payload.pop("plus_ones_dropped", None)
        if notification_payload.get("dedup_key") is None:
            notification_payload.pop("dedup_key", None)
        return notification_payload
    if isinstance(record, NotificationStateUpdateWire):
        payload: dict[str, Any] = {"kind": record.kind}
        for key in (
            "id",
            "ids",
            "muted",
            "until",
            "now",
            "agents",
            "notifications",
            "tab_key",
        ):
            value = getattr(record, key)
            if value is None or value == ():
                continue
            payload[key] = notification_store_wire_to_json_dict(value)
        return payload
    if isinstance(record, NotificationReconcileRequestWire):
        payload = {
            "notifications": notification_store_wire_to_json_dict(
                list(record.notifications)
            )
        }
        if record.reversible_dismiss_marker_key is not None:
            payload["reversible_dismiss_marker_key"] = (
                record.reversible_dismiss_marker_key
            )
        if record.resurface_on_change_key is not None:
            payload["resurface_on_change_key"] = record.resurface_on_change_key
        if record.semantic_change_key is not None:
            payload["semantic_change_key"] = record.semantic_change_key
        if record.legacy_entry_key is not None:
            payload["legacy_entry_key"] = record.legacy_entry_key
        if record.refresh_files:
            payload["refresh_files"] = True
        if record.externalize_limit_bytes is not None:
            payload["externalize_limit_bytes"] = record.externalize_limit_bytes
        return payload
    if hasattr(record, "__dataclass_fields__"):
        return asdict(record)
    return record


def _plus_one_from_dict(data: dict[str, Any]) -> NotificationPlusOne:
    return NotificationPlusOne(
        timestamp=str(data.get("timestamp") or ""),
        sender=str(data.get("sender") or ""),
        note=str(data.get("note") or ""),
    )


def _notification_from_dict(data: dict[str, Any]) -> Notification:
    action_data = {str(k): str(v) for k, v in (data.get("action_data") or {}).items()}
    canonicalize_patch_metadata(action_data)
    plus_ones = [
        _plus_one_from_dict(item)
        for item in data.get("plus_ones") or []
        if isinstance(item, dict)
    ]
    dropped = data.get("plus_ones_dropped") or 0
    return Notification(
        id=str(data["id"]),
        timestamp=str(data["timestamp"]),
        sender=str(data["sender"]),
        icon=None if data.get("icon") is None else str(data["icon"]),
        color=None if data.get("color") is None else str(data["color"]),
        notes=list(data.get("notes") or []),
        files=list(data.get("files") or []),
        tags=[str(item) for item in data.get("tags") or []],
        action=None if data.get("action") is None else str(data["action"]),
        action_data=action_data,
        read=bool(data.get("read", False)),
        dismissed=bool(data.get("dismissed", False)),
        silent=bool(data.get("silent", False)),
        muted=bool(data.get("muted", False)),
        snooze_until=(
            None if data.get("snooze_until") is None else str(data["snooze_until"])
        ),
        resurfaced_at=(
            None if data.get("resurfaced_at") is None else str(data["resurfaced_at"])
        ),
        dismissed_at=(
            None if data.get("dismissed_at") is None else str(data["dismissed_at"])
        ),
        plus_ones=plus_ones,
        plus_ones_dropped=int(dropped),
        dedup_key=(None if data.get("dedup_key") is None else str(data["dedup_key"])),
    )


def _notification_tabs_from_list(data: Any) -> list[_NotificationTabWire]:
    """Decode the ordered tab list, tolerating an older core that omits it."""
    return [
        _NotificationTabWire(**known_field_kwargs(_NotificationTabWire, item))
        for item in data or []
    ]


def notification_tab_classification_from_dict(
    data: dict[str, Any],
) -> NotificationTabClassificationWire:
    """Rehydrate the pure tab-classification result returned by Rust."""
    schema = int(data["schema_version"])
    if schema != NOTIFICATION_STORE_WIRE_SCHEMA_VERSION:
        raise ValueError(
            f"notification store wire schema mismatch: got {schema}, "
            f"expected {NOTIFICATION_STORE_WIRE_SCHEMA_VERSION}"
        )
    return NotificationTabClassificationWire(
        schema_version=schema,
        tabs=_notification_tabs_from_list(data.get("tabs")),
        row_tab_keys={
            str(key): str(value)
            for key, value in (data.get("row_tab_keys") or {}).items()
        },
    )


_NOTIFICATION_SOUND_KINDS = frozenset({"bell", "none", "file"})


def _notification_sound_from_dict(data: dict[str, Any]) -> NotificationSoundWire:
    kind = str(data["kind"])
    if kind not in _NOTIFICATION_SOUND_KINDS:
        raise ValueError(f"unknown notification sound kind: {kind!r}")
    path = data.get("path")
    return NotificationSoundWire(kind=kind, path=None if path is None else str(path))


def notification_deliveries_from_list(
    data: list[dict[str, Any]],
) -> list[NotificationDeliveryWire]:
    """Rehydrate the per-notification deliveries returned by Rust, in input order.

    Old wire responses missing ``telegram`` read as permitted (``True``);
    actual Telegram rules require the updated core. Incompatible-core errors
    are never swallowed: a schema mismatch still raises.
    """
    deliveries: list[NotificationDeliveryWire] = []
    for item in data:
        schema = int(item["schema_version"])
        if schema != NOTIFICATION_STORE_WIRE_SCHEMA_VERSION:
            raise ValueError(
                f"notification store wire schema mismatch: got {schema}, "
                f"expected {NOTIFICATION_STORE_WIRE_SCHEMA_VERSION}"
            )
        toast_rule = item.get("toast_rule")
        sound_rule = item.get("sound_rule")
        telegram_rule = item.get("telegram_rule")
        telegram = item.get("telegram", True)
        if not isinstance(telegram, bool):
            raise ValueError(
                f"notification delivery telegram must be true or false, "
                f"got {telegram!r}"
            )
        deliveries.append(
            NotificationDeliveryWire(
                schema_version=schema,
                toast=bool(item["toast"]),
                sound=_notification_sound_from_dict(item["sound"]),
                toast_rule=None if toast_rule is None else str(toast_rule),
                sound_rule=None if sound_rule is None else str(sound_rule),
                telegram=telegram,
                telegram_rule=None if telegram_rule is None else str(telegram_rule),
            )
        )
    return deliveries


def notification_snapshot_from_dict(
    data: dict[str, Any],
) -> NotificationStoreSnapshotWire:
    schema = int(data["schema_version"])
    if schema != NOTIFICATION_STORE_WIRE_SCHEMA_VERSION:
        raise ValueError(
            f"notification store wire schema mismatch: got {schema}, "
            f"expected {NOTIFICATION_STORE_WIRE_SCHEMA_VERSION}"
        )
    return NotificationStoreSnapshotWire(
        schema_version=schema,
        notifications=[
            _notification_from_dict(item) for item in data.get("notifications") or []
        ],
        counts=_NotificationCountsWire(
            **known_field_kwargs(_NotificationCountsWire, data.get("counts") or {})
        ),
        tabs=_notification_tabs_from_list(data.get("tabs")),
        expired_ids=[str(item) for item in data.get("expired_ids") or []],
        next_snooze_deadline=(
            None
            if data.get("next_snooze_deadline") is None
            else str(data["next_snooze_deadline"])
        ),
        stats=_NotificationStoreStatsWire(
            **known_field_kwargs(_NotificationStoreStatsWire, data.get("stats") or {})
        ),
        generation=int(data.get("generation") or 0),
    )


def notification_update_outcome_from_dict(
    data: dict[str, Any],
) -> NotificationUpdateOutcomeWire:
    schema = int(data["schema_version"])
    if schema != NOTIFICATION_STORE_WIRE_SCHEMA_VERSION:
        raise ValueError(
            f"notification store wire schema mismatch: got {schema}, "
            f"expected {NOTIFICATION_STORE_WIRE_SCHEMA_VERSION}"
        )
    return NotificationUpdateOutcomeWire(
        schema_version=schema,
        matched_count=int(data.get("matched_count", 0)),
        changed_count=int(data.get("changed_count", 0)),
        appended_count=int(data.get("appended_count", 0)),
        rewritten=bool(data.get("rewritten", False)),
        notifications=[
            _notification_from_dict(item) for item in data.get("notifications") or []
        ],
        counts=_NotificationCountsWire(
            **known_field_kwargs(_NotificationCountsWire, data.get("counts") or {})
        ),
        expired_ids=[str(item) for item in data.get("expired_ids") or []],
        next_snooze_deadline=(
            None
            if data.get("next_snooze_deadline") is None
            else str(data["next_snooze_deadline"])
        ),
        stats=_NotificationStoreStatsWire(
            **known_field_kwargs(_NotificationStoreStatsWire, data.get("stats") or {})
        ),
    )


def notification_plus_one_outcome_from_dict(
    data: dict[str, Any],
) -> NotificationPlusOneOutcomeWire:
    schema = int(data["schema_version"])
    if schema != NOTIFICATION_STORE_WIRE_SCHEMA_VERSION:
        raise ValueError(
            f"notification store wire schema mismatch: got {schema}, "
            f"expected {NOTIFICATION_STORE_WIRE_SCHEMA_VERSION}"
        )
    notification_data = data.get("notification")
    return NotificationPlusOneOutcomeWire(
        schema_version=schema,
        action=str(data["action"]),
        id=None if data.get("id") is None else str(data["id"]),
        plus_one_count=int(data.get("plus_one_count", 0)),
        plus_ones_dropped=int(data.get("plus_ones_dropped", 0)),
        notification=(
            None
            if notification_data is None
            else _notification_from_dict(notification_data)
        ),
    )


def notification_reconcile_outcome_from_dict(
    data: dict[str, Any],
) -> NotificationReconcileOutcomeWire:
    schema = int(data["schema_version"])
    if schema != NOTIFICATION_STORE_WIRE_SCHEMA_VERSION:
        raise ValueError(
            f"notification store wire schema mismatch: got {schema}, "
            f"expected {NOTIFICATION_STORE_WIRE_SCHEMA_VERSION}"
        )
    return NotificationReconcileOutcomeWire(
        schema_version=schema,
        created=int(data.get("created", 0)),
        updated=int(data.get("updated", 0)),
        dismissed=int(data.get("dismissed", 0)),
        resurfaced=int(data.get("resurfaced", 0)),
    )


def notification_ack_outcome_from_dict(
    data: dict[str, Any],
) -> NotificationAckOutcomeWire:
    schema = int(data["schema_version"])
    if schema != NOTIFICATION_STORE_WIRE_SCHEMA_VERSION:
        raise ValueError(
            f"notification store wire schema mismatch: got {schema}, "
            f"expected {NOTIFICATION_STORE_WIRE_SCHEMA_VERSION}"
        )
    return NotificationAckOutcomeWire(
        schema_version=schema,
        dismissed_ids=[str(item) for item in data.get("dismissed_ids") or []],
        generation=int(data.get("generation") or 0),
    )


def _unread_completion_index_row_from_dict(
    data: dict[str, Any],
) -> UnreadCompletionIndexRowWire:
    agent = data.get("agent") or {}
    raw_suffix = agent.get("raw_suffix")
    return UnreadCompletionIndexRowWire(
        id=str(data["id"]),
        cl_name=str(agent.get("cl_name") or ""),
        raw_suffix=None if raw_suffix is None else str(raw_suffix),
        read=bool(data.get("read", False)),
        dismissed=bool(data.get("dismissed", False)),
    )


def unread_completion_index_from_dict(
    data: dict[str, Any],
) -> UnreadCompletionIndexWire:
    schema = int(data["schema_version"])
    if schema != NOTIFICATION_STORE_WIRE_SCHEMA_VERSION:
        raise ValueError(
            f"notification store wire schema mismatch: got {schema}, "
            f"expected {NOTIFICATION_STORE_WIRE_SCHEMA_VERSION}"
        )
    return UnreadCompletionIndexWire(
        schema_version=schema,
        generation=int(data.get("generation") or 0),
        rows=[
            _unread_completion_index_row_from_dict(item)
            for item in data.get("rows") or []
        ],
    )


def notification_upsert_outcome_from_dict(
    data: dict[str, Any],
) -> NotificationUpsertOutcomeWire:
    schema = int(data["schema_version"])
    if schema != NOTIFICATION_STORE_WIRE_SCHEMA_VERSION:
        raise ValueError(
            f"notification store wire schema mismatch: got {schema}, "
            f"expected {NOTIFICATION_STORE_WIRE_SCHEMA_VERSION}"
        )
    notification_data = data.get("notification")
    return NotificationUpsertOutcomeWire(
        schema_version=schema,
        action=str(data["action"]),
        id=None if data.get("id") is None else str(data["id"]),
        plus_one_count=int(data.get("plus_one_count", 0)),
        plus_ones_dropped=int(data.get("plus_ones_dropped", 0)),
        superseded_ids=[str(item) for item in data.get("superseded_ids") or []],
        notification=(
            None
            if notification_data is None
            else _notification_from_dict(notification_data)
        ),
    )


__all__ = [
    "NOTIFICATION_STORE_WIRE_SCHEMA_VERSION",
    "NotificationAckOutcomeWire",
    "NotificationAppendRequestWire",
    "NotificationCompactionOutcomeWire",
    "NotificationCompactionRequestWire",
    "NotificationAgentKeyWire",
    "NotificationDeliveryWire",
    "NotificationPlusOneOutcomeWire",
    "NotificationPlusOneRequestWire",
    "NotificationReconcileOutcomeWire",
    "NotificationReconcileRequestWire",
    "NotificationSoundWire",
    "NotificationStateUpdateWire",
    "NotificationStoreSnapshotWire",
    "_NotificationStoreStatsWire",
    "NotificationTabClassificationWire",
    "_NotificationTabWire",
    "NotificationUpdateOutcomeWire",
    "NotificationUpsertOutcomeWire",
    "NotificationUpsertRequestWire",
    "UnreadCompletionIndexRowWire",
    "UnreadCompletionIndexWire",
    "notification_ack_outcome_from_dict",
    "notification_deliveries_from_list",
    "notification_plus_one_outcome_from_dict",
    "notification_reconcile_outcome_from_dict",
    "notification_snapshot_from_dict",
    "notification_tab_classification_from_dict",
    "notification_store_wire_to_json_dict",
    "notification_update_outcome_from_dict",
    "notification_upsert_outcome_from_dict",
    "unread_completion_index_from_dict",
]
