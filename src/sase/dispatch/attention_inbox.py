"""Project remote fleet attention inventory into the durable notification inbox.

Each remote request owns one row, keyed on its origin installation and request
id. Dismissal and read are local browsing state, never an answer to the remote
request: a user dismissal sticks for the revision it was made on, and a new
revision updates the same row and resurfaces it for renewed review. Only the
reconciler's own auto-dismissals are reversible within a revision.
"""

from __future__ import annotations

from typing import Any

from sase.dispatch._attention_inbox_project import (
    FollowedAttentionCandidate,
    ProjectedFollowedAttention,
    project_followed_attention_notifications,
    remote_attention_from_notification,
)
from sase.dispatch._attention_inbox_reconcile import reconcile_remote_attention_inbox
from sase.dispatch._attention_inbox_shared import (
    REMOTE_ATTENTION_ALIAS_ACTION_DATA_KEY,
    REMOTE_ATTENTION_AUTO_DISMISSED_ACTION_DATA_KEY,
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
)
from sase.dispatch.federation import (
    FEDERATION_IPC_SCHEMA_VERSION,
    build_federation_facade,
    load_federation_config,
)

_FLEET_SCHEMA_VERSION = 1
_INBOX_PAGE_LIMIT = 100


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
    "reconcile_remote_attention_inbox",
    "remote_attention_from_notification",
]
