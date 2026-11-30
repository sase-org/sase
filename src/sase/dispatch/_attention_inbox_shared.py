"""Shared types, constants, and helpers for remote attention inbox projection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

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

# Inventory-entry payload keys that change on every poll without carrying new
# reviewable content. `observed_at_unix` is stamped locally per poll in
# `_coerce_pending_entry`; the remote-attention modal uses it only for a
# display-only age label (and as a fetch hint), so a slightly stale value is
# acceptable. The rest of the entry payload (kind, title, summary, options,
# revision, ...) was inspected and carries no other per-poll noise such as
# cache ages — if the remote schema gains one, add its key here.
VOLATILE_REMOTE_ATTENTION_ENTRY_KEYS = frozenset({"observed_at_unix"})


@dataclass(frozen=True)
class InventoryEntry:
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
        return remote_attention_dedup_key(
            origin_installation_id=self.origin_installation_id,
            request_id=self.request_id,
        )


@dataclass(frozen=True)
class CoveredHost:
    alias: str
    origin_installation_id: str | None
    can_settle_absences: bool


@dataclass(frozen=True)
class InboxPolicy:
    suppress: bool
    panel: str
    semantic_digest: str | None = None
    source_action: str | None = None


def remote_attention_dedup_key(
    *,
    origin_installation_id: str,
    request_id: str,
) -> str:
    return f"remote-attention:{origin_installation_id}:{request_id}"


def stripped_string(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()


def revision_string(value: object) -> str:
    if isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return value.strip()
    return ""
