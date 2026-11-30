"""Remote fleet attention: toast dedupe and the answer/approve action."""

from __future__ import annotations

from typing import Any

from sase.dispatch.attention_inbox import REMOTE_ATTENTION_NOTIFICATION_ACTION

from ._remote_attention_actions import RemoteAttentionActionsMixin
from ._remote_attention_common import (
    FLEET_ATTENTION_INVENTORY_NETWORK_REFRESH_SECONDS,
    has_pending_remote_attention,
)
from ._remote_attention_inventory import RemoteAttentionInventoryMixin
from ._remote_attention_notices import RemoteAttentionNoticesMixin


def handle_remote_attention_notification(app: Any, notification: Any) -> bool:
    """Open a remote attention notification in the reusable answer modal."""
    opener = getattr(app, "_open_remote_attention_notification", None)
    if not callable(opener):
        return False
    return bool(opener(notification))


class RemoteAttentionMixin(
    RemoteAttentionInventoryMixin,
    RemoteAttentionNoticesMixin,
    RemoteAttentionActionsMixin,
):
    """Remote attention polling, notices, and answer/approve actions."""


__all__ = [
    "REMOTE_ATTENTION_NOTIFICATION_ACTION",
    "RemoteAttentionMixin",
    "handle_remote_attention_notification",
    "has_pending_remote_attention",
]
