"""Parse fleet attention inventory responses and decide inbox policies."""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping
from typing import Any

from sase.core.rust import require_rust_binding
from sase.dispatch._attention_inbox_shared import (
    REMOTE_ATTENTION_NOTIFICATION_PANEL,
    CoveredHost,
    InboxPolicy,
    InventoryEntry,
    revision_string,
    stripped_string,
)


def inventory_entries(
    response: Mapping[str, Any],
) -> tuple[list[InventoryEntry], list[CoveredHost]]:
    entries: list[InventoryEntry] = []
    covered_hosts: list[CoveredHost] = []
    hosts = response.get("hosts")
    if not isinstance(hosts, Iterable) or isinstance(hosts, (str, bytes, bytearray)):
        return entries, covered_hosts
    for host in hosts:
        if not isinstance(host, Mapping):
            continue
        alias = stripped_string(host.get("alias")) or "remote"
        host_origin = stripped_string(host.get("installation_id")) or stripped_string(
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
            CoveredHost(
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


def inbox_policies(entries: list[InventoryEntry]) -> list[InboxPolicy]:
    if not entries:
        return []
    fallback = [
        InboxPolicy(suppress=False, panel=REMOTE_ATTENTION_NOTIFICATION_PANEL)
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
    decisions: list[InboxPolicy] = []
    for raw in raw_decisions:
        if not isinstance(raw, Mapping):
            return fallback
        panel = stripped_string(raw.get("panel")) or REMOTE_ATTENTION_NOTIFICATION_PANEL
        digest = raw.get("semantic_digest")
        source = raw.get("source_action")
        decisions.append(
            InboxPolicy(
                suppress=bool(raw.get("suppress")),
                panel=panel,
                semantic_digest=stripped_string(digest) or None,
                source_action=stripped_string(source) or None,
            )
        )
    return decisions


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
        if stripped_string(item.get("outcome")) != "available":
            continue
        context = item.get("context")
        if not isinstance(context, Mapping):
            continue
        request_key = item.get("request_key")
        if not isinstance(request_key, Mapping):
            request_key = context.get("request_key")
        if not isinstance(request_key, Mapping):
            continue
        origin = stripped_string(request_key.get("origin_installation_id"))
        request_id = stripped_string(request_key.get("request_id"))
        revision = revision_string(item.get("raw_revision"))
        if not revision:
            revision = revision_string(context.get("raw_revision"))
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


def _coerce_pending_entry(
    raw: object,
    *,
    alias: str,
    host_origin_installation_id: str | None,
    observed_at_unix: float | None,
    contexts: Mapping[tuple[str, str, str], dict[str, Any]] | None = None,
) -> InventoryEntry | None:
    if not isinstance(raw, Mapping):
        return None
    if raw.get("state") != "pending":
        return None
    request_key = raw.get("request_key")
    if not isinstance(request_key, Mapping):
        return None
    request_id = stripped_string(request_key.get("request_id"))
    if not request_id:
        return None
    origin = stripped_string(request_key.get("origin_installation_id"))
    if not origin:
        origin = host_origin_installation_id or alias
    revision = revision_string(raw.get("revision"))
    if not revision:
        return None
    entry = copy.deepcopy(dict(raw))
    entry.setdefault("observed_at_unix", observed_at_unix)
    identity = (origin, request_id, revision)
    context = None if contexts is None else contexts.get(identity)
    return InventoryEntry(
        alias=alias,
        origin_installation_id=origin,
        request_id=request_id,
        revision=revision,
        entry=entry,
        observed_at_unix=observed_at_unix,
        context=context,
    )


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


def _float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None
