"""Project remote attention inventory entries into durable notification shape."""

from __future__ import annotations

import copy
import json
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sase.dispatch._attention_inbox_inventory import inbox_policies
from sase.dispatch._attention_inbox_shared import (
    REMOTE_ATTENTION_ALIAS_ACTION_DATA_KEY,
    REMOTE_ATTENTION_BEADS_PANEL,
    REMOTE_ATTENTION_ENTRY_ACTION_DATA_KEY,
    REMOTE_ATTENTION_KIND_ACTION_DATA_KEY,
    REMOTE_ATTENTION_NOTIFICATION_ACTION,
    REMOTE_ATTENTION_NOTIFICATION_PANEL,
    REMOTE_ATTENTION_NOTIFICATION_SENDER,
    REMOTE_ATTENTION_ORIGIN_ACTION_DATA_KEY,
    REMOTE_ATTENTION_REQUEST_ID_ACTION_DATA_KEY,
    REMOTE_ATTENTION_REVISION_ACTION_DATA_KEY,
    REMOTE_ATTENTION_SEMANTIC_DIGEST_ACTION_DATA_KEY,
    REMOTE_ATTENTION_SOURCE_ACTION_ACTION_DATA_KEY,
    VOLATILE_REMOTE_ATTENTION_ENTRY_KEYS,
    InventoryEntry,
    revision_string,
    stripped_string,
)
from sase.notification_gates.presentation import (
    GATE_CHIP_COLOR_ACTION_DATA_KEY,
    GATE_CHIP_GLYPH_ACTION_DATA_KEY,
    GATE_CHIP_LABEL_ACTION_DATA_KEY,
    GATE_PANEL_ACTION_DATA_KEY,
    GATE_PANEL_ICON_ACTION_DATA_KEY,
    GATE_TITLE_ACTION_DATA_KEY,
)
from sase.notifications.models import Notification, normalize_notification_tags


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
    usable: list[tuple[FollowedAttentionCandidate, InventoryEntry]] = []
    for candidate in candidates:
        entry = _candidate_inventory_entry(candidate)
        if entry is None:
            continue
        usable.append((candidate, entry))
    if not usable:
        return []
    policies = inbox_policies([entry for _, entry in usable])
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
                    if key not in VOLATILE_REMOTE_ATTENTION_ENTRY_KEYS
                },
            )
        )
    return projected


def project_remote_attention_notification(
    entry: InventoryEntry,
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
    kind = stripped_string(entry.entry.get("kind")) or "gate"
    title = stripped_string(entry.entry.get("title")) or (
        "Remote question" if kind == "question" else "Remote gate"
    )
    summary = stripped_string(entry.entry.get("summary"))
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


def _candidate_inventory_entry(
    candidate: FollowedAttentionCandidate,
) -> InventoryEntry | None:
    """Build the inbox inventory entry for one followed-row candidate."""
    raw = candidate.entry
    if not isinstance(raw, Mapping):
        return None
    request_key = raw.get("request_key")
    request_id = (
        stripped_string(request_key.get("request_id"))
        if isinstance(request_key, Mapping)
        else ""
    )
    if not request_id:
        return None
    origin = (
        stripped_string(request_key.get("origin_installation_id"))
        if isinstance(request_key, Mapping)
        else ""
    )
    if not origin:
        origin = (
            stripped_string(candidate.origin_installation_id) or candidate.alias
        ).strip()
    if not origin:
        return None
    revision = revision_string(raw.get("revision"))
    if not revision:
        return None
    entry = copy.deepcopy(dict(raw))
    if candidate.observed_at_unix is not None:
        entry.setdefault("observed_at_unix", candidate.observed_at_unix)
    context = (
        dict(candidate.context) if isinstance(candidate.context, Mapping) else None
    )
    return InventoryEntry(
        alias=candidate.alias,
        origin_installation_id=origin,
        request_id=request_id,
        revision=revision,
        entry=entry,
        observed_at_unix=candidate.observed_at_unix,
        context=context,
    )


def _iso_from_unix(value: float) -> str:
    return datetime.fromtimestamp(value, tz=UTC).isoformat()
