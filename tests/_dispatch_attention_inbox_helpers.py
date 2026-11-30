"""Shared helpers for the ``test_dispatch_attention_inbox_*`` test modules.

Split from ``tests.test_dispatch_attention_inbox``. Public helpers used by more
than one split module live here under public names so no new module imports
a ``_``-prefixed name from another new module.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

__all__ = [
    "DIGEST",
    "INSTALLATION_ID",
    "OBSERVED_AT",
    "attention_contexts",
    "bead_context",
    "entry",
    "inbox_notification_store_file",
    "patch_local_bead_coverage",
    "response",
]

_SNAPSHOT_LOCAL_BEAD_COVERAGE = (
    "sase.dispatch._attention_inbox_inventory._snapshot_local_bead_coverage"
)


def patch_local_bead_coverage(
    monkeypatch: pytest.MonkeyPatch,
    *project_ids: str,
    complete: bool = True,
) -> None:
    monkeypatch.setattr(
        _SNAPSHOT_LOCAL_BEAD_COVERAGE,
        lambda: (tuple(project_ids), complete),
    )


INSTALLATION_ID = "sase_inst_v1_" + "a" * 64
OBSERVED_AT = 1_800_000_000.0


@pytest.fixture(name="notification_store_file")
def inbox_notification_store_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    notifications_dir = tmp_path / "notifications"
    notifications_file = notifications_dir / "notifications.jsonl"
    monkeypatch.setattr(
        "sase.notifications.store.NOTIFICATIONS_DIR", str(notifications_dir)
    )
    monkeypatch.setattr(
        "sase.notifications.store.NOTIFICATIONS_FILE", str(notifications_file)
    )
    patch_local_bead_coverage(monkeypatch)
    return notifications_file


def entry(
    *,
    revision: int = 1,
    request_id: str = "gate-00000001",
    kind: str = "gate",
    state: str = "pending",
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "kind": kind,
        "state": state,
        "request_key": {
            "schema_version": 1,
            "origin_installation_id": INSTALLATION_ID,
            "request_id": request_id,
            "pending_action_prefix": request_id[:8],
        },
        "revision": revision,
        "logical_key": None,
        "logical_locator": None,
        "title": "Approve deploy",
        "summary": "Deployment gate waiting on the owner",
        # Real fleet wires carry a schema_version on every option, and the
        # Rust notice binding validates the full wire shape.
        "options": [{"schema_version": 1, "id": "approve", "label": "Approve"}],
        "feedback_required": False,
        "question_form": None,
        "preview": None,
        "settled_by_host_label": None,
        "settled_response": None,
    }


def response(
    entries: list[dict[str, Any]],
    *,
    alias: str = "apollo",
    cached: bool = False,
    freshness: str = "fresh",
    partial: bool = False,
    has_more: bool = False,
    next_cursor: str | None = None,
    attention_contexts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    host: dict[str, Any] = {
        "schema_version": 1,
        "alias": alias,
        "installation_id": INSTALLATION_ID,
        "status": "ok",
        "cached": cached,
        "payload": {
            "schema_version": 1,
            "observed_at_unix": OBSERVED_AT,
            "freshness": {
                "schema_version": 1,
                "freshness": freshness,
                "partial": partial,
                "refreshed_at_unix": OBSERVED_AT,
                "error": None,
            },
            "page": {
                "schema_version": 1,
                "entries": entries,
                "limit": 100,
                "total_matching_entries": len(entries),
                "next_cursor": next_cursor,
                "has_more": has_more,
            },
        },
        "error": None,
    }
    if attention_contexts is not None:
        host["attention_contexts"] = attention_contexts
    return {
        "schema_version": 1,
        "operation": "attention_inventory",
        "configured_hosts": 1,
        "hosts": [host],
    }


DIGEST = "a" * 64


def bead_context(
    *,
    request_id: str = "gate-00000001",
    revision: int = 1,
    project_id: str = "sase",
    bead_id: str = "sase-1abc",
    identity_coverage: str = "complete",
    omitted_target_count: int = 0,
    extra_targets: list[dict[str, Any]] | None = None,
    digest: str = DIGEST,
    source_action: str = "task_triage",
) -> dict[str, Any]:
    targets = [
        {
            "schema_version": 1,
            "project_id": project_id,
            "bead_id": bead_id,
        }
    ]
    if extra_targets:
        targets.extend(extra_targets)
    return {
        "schema_version": 1,
        "request_key": {
            "schema_version": 7,
            "origin_installation_id": INSTALLATION_ID,
            "request_id": request_id,
            "pending_action_prefix": request_id[:8],
        },
        "raw_revision": revision,
        "source_action": source_action,
        "identity_coverage": identity_coverage,
        "targets": targets,
        "omitted_target_count": omitted_target_count,
        "semantic_revision": {"schema_version": 1, "digest": digest},
    }


def attention_contexts(*contexts: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "observed_at_unix": OBSERVED_AT,
        "items": [
            {
                "request_key": context["request_key"],
                "raw_revision": context["raw_revision"],
                "outcome": "available",
                "context": context,
            }
            for context in contexts
        ],
    }
