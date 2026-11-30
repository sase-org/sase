"""Shared helpers for remote fleet attention."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from ._remote_lifecycle import is_remote_fleet_agent, remote_capability_enabled

if TYPE_CHECKING:
    from ...models import Agent

FLEET_ATTENTION_INVENTORY_NETWORK_REFRESH_SECONDS = 60.0

_ATTENTION_CAPABILITY_BY_KIND = {
    "question": "attention.answer_question",
    "gate": "attention.approve_gate",
}


def has_pending_remote_attention(agent: Agent | None) -> bool:
    """Return whether *agent* carries a pending, capability-backed attention entry."""
    if not is_remote_fleet_agent(agent):
        return False
    attention = getattr(agent, "fleet_attention", None)
    if not isinstance(attention, Mapping) or attention.get("state") != "pending":
        return False
    capability = _ATTENTION_CAPABILITY_BY_KIND.get(str(attention.get("kind")))
    return bool(capability and remote_capability_enabled(agent, capability))  # type: ignore[arg-type]


def request_id_from_attention(entry: Mapping[str, Any]) -> str | None:
    request_key = entry.get("request_key")
    if not isinstance(request_key, Mapping):
        return None
    request_id = request_key.get("request_id")
    return request_id if isinstance(request_id, str) and request_id else None
