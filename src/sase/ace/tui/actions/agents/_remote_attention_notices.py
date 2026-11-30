"""Followed remote-attention toast projection and delivery."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.dispatch.attention_inbox import (
    REMOTE_ATTENTION_ENTRY_ACTION_DATA_KEY,
    REMOTE_ATTENTION_NOTIFICATION_SENDER,
    REMOTE_ATTENTION_ORIGIN_ACTION_DATA_KEY,
    REMOTE_ATTENTION_REQUEST_ID_ACTION_DATA_KEY,
    REMOTE_ATTENTION_REVISION_ACTION_DATA_KEY,
    REMOTE_ATTENTION_SEMANTIC_DIGEST_ACTION_DATA_KEY,
    FollowedAttentionCandidate,
    ProjectedFollowedAttention,
    project_followed_attention_notifications,
)
from sase.dispatch.attention_notices import decide_and_persist_attention_notices

from ...util.pump_tasks import spawn_pump_free_task
from ._remote_attention_common import request_id_from_attention

if TYPE_CHECKING:
    from ...models import Agent
    from ...models.fleet_agents import FleetRowsProjection

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class _FollowedAttentionPending:
    """One pending followed row carried off the Textual message pump."""

    alias: str
    origin_installation_id: str | None
    entry: dict[str, Any]
    context: dict[str, Any] | None
    observed_at_unix: float | None


def _pending_attention_rows(
    projection: FleetRowsProjection,
) -> list[_FollowedAttentionPending]:
    """Collect pending followed rows keyed by full origin/request identity.

    Duplicate request IDs on two hosts are distinct rows: dedupe covers the
    (origin, request) pair, never the bare request ID.
    """
    seen: set[tuple[str, str]] = set()
    result: list[_FollowedAttentionPending] = []
    for row in (*projection.focus_rows, *projection.fleet_rows):
        attention = getattr(row, "fleet_attention", None)
        if not isinstance(attention, Mapping) or attention.get("state") != "pending":
            continue
        request_id = request_id_from_attention(attention)
        if not request_id:
            continue
        origin = _pending_origin(row, attention)
        if not origin:
            continue
        identity = (origin, request_id)
        if identity in seen:
            continue
        seen.add(identity)
        context = getattr(row, "fleet_attention_context", None)
        observed = attention.get("observed_at_unix")
        if not isinstance(observed, (int, float)) or isinstance(observed, bool):
            observed = getattr(row, "fleet_observed_at_unix", None)
        if isinstance(observed, bool) or not isinstance(observed, (int, float)):
            observed = None
        result.append(
            _FollowedAttentionPending(
                alias=getattr(row, "fleet_origin_alias", None) or "a remote host",
                origin_installation_id=origin,
                entry=dict(attention),
                context=dict(context) if isinstance(context, Mapping) else None,
                observed_at_unix=observed,
            )
        )
    return result


def _pending_origin(row: Agent, attention: Mapping[str, Any]) -> str | None:
    request_key = attention.get("request_key")
    if isinstance(request_key, Mapping):
        origin = request_key.get("origin_installation_id")
        if isinstance(origin, str) and origin:
            return origin
    origin = getattr(row, "fleet_origin_installation_id", None)
    if isinstance(origin, str) and origin:
        return origin
    return None


def _decide_followed_attention_toasts(
    pending: list[_FollowedAttentionPending],
    *,
    now_unix: float | None = None,
    ledger_path: Path | None = None,
) -> list[str]:
    """Return direct-toast messages for newly announced followed attention.

    Runs on a worker hop, never the Textual message pump: it snapshots local
    bead coverage, projects the exact inbox notification shape, resolves
    delivery rules, and persists the notice ledger. Locally covered echoes
    never toast; unique remote gates honor their resolved delivery; muted or
    ruled-out arrivals are recorded as observed so a later refresh does not
    replay them. Direct toasts add no extra sound.
    """
    from sase.notifications.delivery import resolve_notification_deliveries

    now = time.time() if now_unix is None else now_unix
    candidates = [
        FollowedAttentionCandidate(
            alias=item.alias,
            origin_installation_id=item.origin_installation_id,
            entry=item.entry,
            context=item.context,
            observed_at_unix=item.observed_at_unix,
        )
        for item in pending
    ]
    projected: list[ProjectedFollowedAttention] = (
        project_followed_attention_notifications(candidates, now_unix=now)
    )
    retained: list[ProjectedFollowedAttention] = [
        item for item in projected if not item.suppress
    ]
    if not retained:
        return []
    prior_entries = (
        _durable_prior_entries()
        if any(item.semantic_digest for item in retained)
        else {}
    )
    announced = decide_and_persist_attention_notices(
        [item.entry for item in retained],
        semantic_digests=[item.semantic_digest for item in retained],
        prior_entries=prior_entries,
        now_unix=now,
        path=ledger_path,
    )
    announced_keys = set()
    for entry in announced:
        key = _announced_identity(entry)
        if key is not None:
            announced_keys.add(key)
    toastable = [
        item.notification
        for item in retained
        if _notification_identity(item.notification) in announced_keys
    ]
    if not toastable:
        return []
    deliveries = resolve_notification_deliveries(toastable)
    messages: list[str] = []
    for notification, delivery in zip(toastable, deliveries, strict=True):
        if not delivery.toast:
            continue
        notes = notification.notes
        if notes:
            messages.append(notes[0])
    return messages


def _announced_identity(entry: Mapping[str, Any]) -> tuple[str, str, str] | None:
    request_key = entry.get("request_key")
    if not isinstance(request_key, Mapping):
        return None
    origin = request_key.get("origin_installation_id")
    request_id = request_key.get("request_id")
    revision = entry.get("revision")
    if (
        not isinstance(origin, str)
        or not origin
        or not isinstance(request_id, str)
        or not request_id
    ):
        return None
    return (origin, request_id, _revision_text(revision))


def _notification_identity(notification: Any) -> tuple[str, str, str] | None:
    data = getattr(notification, "action_data", None)
    if not isinstance(data, Mapping):
        return None
    origin = data.get(REMOTE_ATTENTION_ORIGIN_ACTION_DATA_KEY)
    request_id = data.get(REMOTE_ATTENTION_REQUEST_ID_ACTION_DATA_KEY)
    revision = data.get(REMOTE_ATTENTION_REVISION_ACTION_DATA_KEY)
    if (
        not isinstance(origin, str)
        or not origin
        or not isinstance(request_id, str)
        or not request_id
    ):
        return None
    return (origin, request_id, _revision_text(revision))


def _revision_text(revision: Any) -> str:
    if isinstance(revision, bool):
        return ""
    if isinstance(revision, int):
        return str(revision)
    if isinstance(revision, str):
        return revision.strip()
    return ""


def _durable_prior_entries() -> dict[str, dict[str, Any]]:
    """Index durable remote-attention rows for upgrade-time comparison.

    Keys are request dedup keys; values carry the stored semantic digest and
    raw entry JSON so a ledger that predates semantic baselines can still tell
    corroboration-only refreshes from reviewable changes.
    """
    from sase.notifications.store import load_notifications

    priors: dict[str, dict[str, Any]] = {}
    try:
        rows = load_notifications(include_dismissed=True)
    except Exception:
        return priors
    for row in rows:
        if row.sender != REMOTE_ATTENTION_NOTIFICATION_SENDER:
            continue
        if not row.dedup_key:
            continue
        data = row.action_data or {}
        digest = data.get(REMOTE_ATTENTION_SEMANTIC_DIGEST_ACTION_DATA_KEY)
        entry_json = data.get(REMOTE_ATTENTION_ENTRY_ACTION_DATA_KEY)
        priors[row.dedup_key] = {
            "semantic_digest": digest if isinstance(digest, str) else None,
            "entry_json": entry_json if isinstance(entry_json, str) else None,
        }
    return priors


class RemoteAttentionNoticesMixin:
    """Remote-attention behavior for the Agents application."""

    def _announce_remote_attention(self, projection: FleetRowsProjection) -> None:
        pending = _pending_attention_rows(projection)
        if not pending:
            return
        task = spawn_pump_free_task(
            self,
            self._announce_remote_attention_async(pending),
            name="sase-agents-fleet-attention-notice",
            registry_attr="_agents_fleet_async_tasks",
        )
        if task is None:
            log.debug("could not schedule remote attention notice task")

    async def _announce_remote_attention_async(
        self,
        pending: list[_FollowedAttentionPending],
    ) -> None:
        try:
            messages = await asyncio.to_thread(
                _decide_followed_attention_toasts, pending
            )
        except Exception:
            log.debug("attention notice decision failed", exc_info=True)
            return
        for message in messages:
            self.notify(message)  # type: ignore[attr-defined]
