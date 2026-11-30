"""Cross-layer acceptance for versioned remote bead attention."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase.ace.tui.actions.agents import _remote_attention
from sase.core.rust import require_rust_binding
from sase.dispatch import attention, attention_inbox
from sase.dispatch.models import DispatchConfig, MachineRecord, ProviderSettings
from sase.notifications.store import load_notifications, rewrite_notifications
from tests._dispatch_attention_inbox_helpers import (
    INSTALLATION_ID,
    OBSERVED_AT,
    attention_contexts,
    entry,
    inbox_notification_store_file,  # noqa: F401
    response,
)
from tests.conftest import redirect_sase_home

_REQUEST_ID = "gate-00000001"
_PROJECT_ID = "sase"
_BEAD_ID = "sase-1abc"
_TITLE = "sase-1abc — Fix the remote inbox"


def _owner_context(
    revision: int,
    *,
    plus_one_count: int = 0,
    description: str = "Keep the remote task gate reviewable.",
) -> dict[str, Any]:
    request_key = {
        "schema_version": require_rust_binding("fleet_contract_schema_version")(),
        "origin_installation_id": INSTALLATION_ID,
        "request_id": _REQUEST_ID,
        "pending_action_prefix": _REQUEST_ID[:8],
    }
    facts = {
        "schema_version": 1,
        "request_key": request_key,
        "raw_revision": revision,
        "source_action": "TaskTriage",
        "title": _TITLE,
        "authored_description": description,
        "authored_notes": "",
        "envelope": {
            "schema_version": 3,
            "kind": "task_triage",
            "payload": {
                "bead_id": _BEAD_ID,
                "project": _PROJECT_ID,
                "title": "Fix the remote inbox",
                "size": "medium",
                "refs": [],
                "plus_one_count": plus_one_count,
                "plus_one_evidence": ([{"note": "corroboration"}] * plus_one_count),
                "close_history": [],
                "task_type": "bug",
                "task_type_fields": {},
            },
            "options": [{"id": "launch", "label": "Launch", "feedback": "optional"}],
        },
    }
    return require_rust_binding("fleet_project_attention_context")(facts)


def _owner_entry(revision: int, *, summary: str | None = None) -> dict[str, Any]:
    result = entry(revision=revision, request_id=_REQUEST_ID)
    result["request_key"]["schema_version"] = require_rust_binding(
        "fleet_contract_schema_version"
    )()
    result["title"] = _TITLE
    result["summary"] = summary or "Deployment gate waiting on the owner"
    result["options"] = [{"schema_version": 1, "id": "launch", "label": "Launch"}]
    return result


def _owner_response(
    revision: int,
    *,
    plus_one_count: int = 0,
    description: str = "Keep the remote task gate reviewable.",
) -> tuple[dict[str, Any], dict[str, Any]]:
    context = _owner_context(
        revision,
        plus_one_count=plus_one_count,
        description=description,
    )
    summary = "Deployment gate waiting on the owner"
    if plus_one_count:
        summary += f" [+{plus_one_count}]"
    payload = response(
        [_owner_entry(revision, summary=summary)],
        attention_contexts=attention_contexts(context),
    )
    return payload, context


def _followed(entry_wire: dict[str, Any], context: dict[str, Any]) -> Any:
    return _remote_attention._FollowedAttentionPending(  # noqa: SLF001
        alias="apollo",
        origin_installation_id=INSTALLATION_ID,
        entry=entry_wire,
        context=context,
        observed_at_unix=OBSERVED_AT,
    )


def _set_coverage(monkeypatch: pytest.MonkeyPatch, *project_ids: str) -> None:
    monkeypatch.setattr(
        attention_inbox,
        "_snapshot_local_bead_coverage",
        lambda: (tuple(project_ids), True),
    )


def test_mixed_upgrade_orders_keep_legacy_inventory_and_fallback(
    notification_store_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del notification_store_file
    _set_coverage(monkeypatch)
    new_owner, _context = _owner_response(1)
    legacy_payload = new_owner["hosts"][0]["payload"]

    # A new owner keeps context beside the unchanged strict inventory wire,
    # so an old reader can continue using the inventory endpoint.
    assert "attention_contexts" in new_owner["hosts"][0]
    assert "attention_contexts" not in legacy_payload
    assert "identity_coverage" not in legacy_payload["page"]["entries"][0]
    validated_legacy_payload = require_rust_binding(
        "fleet_validate_attention_inventory_response"
    )(legacy_payload)
    assert (
        validated_legacy_payload["schema_version"] == legacy_payload["schema_version"]
    )
    assert (
        validated_legacy_payload["page"]["entries"][0]["request_key"]["request_id"]
        == _REQUEST_ID
    )

    # A new reader talking to an old owner gets no context and keeps the
    # existing Attention-panel/raw-revision behavior until that owner upgrades.
    rewrite_notifications([])
    legacy_response = response([_owner_entry(1)])
    attention_inbox.reconcile_remote_attention_inbox(
        legacy_response, now_unix=OBSERVED_AT
    )
    [first] = load_notifications()
    assert first.action_data["panel"] == "attention"

    next_entry = _owner_entry(2, summary="Deployment gate waiting on the owner [+1]")
    attention_inbox.reconcile_remote_attention_inbox(
        response([next_entry]), now_unix=OBSERVED_AT + 60
    )
    [updated] = load_notifications()
    assert updated.action_data["panel"] == "attention"
    assert (
        updated.action_data[attention_inbox.REMOTE_ATTENTION_REVISION_ACTION_DATA_KEY]
        == "2"
    )
    assert updated.resurfaced_at is not None


def test_context_upgrade_is_quiet_until_semantic_edit_and_answers_latest_revision(
    notification_store_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    del notification_store_file
    _set_coverage(monkeypatch)

    # Persist a row and notice ledger from before context support. Adding the
    # matching owner context must establish a baseline without an alert burst.
    attention_inbox.reconcile_remote_attention_inbox(
        response([_owner_entry(1)]), now_unix=OBSERVED_AT
    )
    [old_row] = load_notifications()
    old_row.read = True
    rewrite_notifications([old_row])

    ledger = tmp_path / "attention_notices.json"
    ledger.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "entries": [
                    {
                        "schema_version": require_rust_binding(
                            "fleet_contract_schema_version"
                        )(),
                        "request_key": {
                            "schema_version": require_rust_binding(
                                "fleet_contract_schema_version"
                            )(),
                            "origin_installation_id": INSTALLATION_ID,
                            "request_id": _REQUEST_ID,
                            "pending_action_prefix": _REQUEST_ID[:8],
                        },
                        "announced_revision": 1,
                        "announced_at_unix_ms": int(OBSERVED_AT * 1000),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    first_response, first_context = _owner_response(1)
    baseline_outcome = attention_inbox.reconcile_remote_attention_inbox(
        first_response, now_unix=OBSERVED_AT + 10
    )
    [baseline_row] = load_notifications(include_dismissed=True)
    assert baseline_outcome.created == 0
    assert baseline_row.read is True
    assert baseline_row.resurfaced_at is None
    assert baseline_row.action_data["panel"] == "beads"
    assert (
        _remote_attention._decide_followed_attention_toasts(  # noqa: SLF001
            [_followed(_owner_entry(1), first_context)],
            now_unix=OBSERVED_AT + 10,
            ledger_path=ledger,
        )
        == []
    )
    baseline_ledger = json.loads(ledger.read_text(encoding="utf-8"))
    assert baseline_ledger["schema_version"] == 2
    assert baseline_ledger["semantic_baselines"]

    # Local project enablement suppresses the now-covered echo; disabling it
    # restores the still-pending row. Two +1s update the raw answer entry but
    # remain quiet in both the inbox and followed-row announcement path.
    _set_coverage(monkeypatch, _PROJECT_ID)
    attention_inbox.reconcile_remote_attention_inbox(
        first_response, now_unix=OBSERVED_AT + 20
    )
    [covered] = load_notifications(include_dismissed=True)
    assert covered.dismissed is True
    assert (
        covered.action_data[
            attention_inbox.REMOTE_ATTENTION_AUTO_DISMISSED_ACTION_DATA_KEY
        ]
        == "true"
    )
    _set_coverage(monkeypatch)
    attention_inbox.reconcile_remote_attention_inbox(
        first_response, now_unix=OBSERVED_AT + 30
    )
    [restored] = load_notifications()
    assert restored.dismissed is False
    assert restored.action_data["panel"] == "beads"
    # Uncovering a row the reconciler auto-dismissed intentionally resurfaces
    # it as unread. Simulate reading it before exercising quiet corroboration.
    assert restored.read is False
    restored.read = True
    rewrite_notifications([restored])
    assert (
        _remote_attention._decide_followed_attention_toasts(  # noqa: SLF001
            [_followed(_owner_entry(1), first_context)],
            now_unix=OBSERVED_AT + 30,
            ledger_path=ledger,
        )
        == []
    )

    prior_digest = first_context["semantic_revision"]["digest"]
    for count in (1, 2):
        revision = count + 1
        corroborated_response, corroborated_context = _owner_response(
            revision, plus_one_count=count
        )
        assert corroborated_context["semantic_revision"]["digest"] == prior_digest
        attention_inbox.reconcile_remote_attention_inbox(
            corroborated_response, now_unix=OBSERVED_AT + 30 + revision
        )
        [quiet_row] = load_notifications(include_dismissed=True)
        assert quiet_row.read is True
        assert quiet_row.dismissed is False
        assert quiet_row.resurfaced_at is None
        assert quiet_row.action_data[
            attention_inbox.REMOTE_ATTENTION_REVISION_ACTION_DATA_KEY
        ] == str(revision)
        assert (
            _remote_attention._decide_followed_attention_toasts(  # noqa: SLF001
                [
                    _followed(
                        corroborated_response["hosts"][0]["payload"]["page"]["entries"][
                            0
                        ],
                        corroborated_context,
                    )
                ],
                now_unix=OBSERVED_AT + 30 + revision,
                ledger_path=ledger,
            )
            == []
        )

    # A reviewable description edit changes the semantic revision and
    # resurfaces once. The durable answer payload still carries raw revision 4.
    edited_response, edited_context = _owner_response(
        4,
        plus_one_count=2,
        description="The owner changed the work required for this review.",
    )
    assert edited_context["semantic_revision"]["digest"] != prior_digest
    edit_outcome = attention_inbox.reconcile_remote_attention_inbox(
        edited_response, now_unix=OBSERVED_AT + 90
    )
    [edited_row] = load_notifications()
    assert edit_outcome.updated == 1
    assert edited_row.read is False
    assert edited_row.dismissed is False
    assert edited_row.resurfaced_at is not None
    edited_entry = edited_response["hosts"][0]["payload"]["page"]["entries"][0]
    assert _remote_attention._decide_followed_attention_toasts(  # noqa: SLF001
        [_followed(edited_entry, edited_context)],
        now_unix=OBSERVED_AT + 90,
        ledger_path=ledger,
    ) == [f"apollo: {_TITLE}"]
    assert (
        _remote_attention._decide_followed_attention_toasts(  # noqa: SLF001
            [_followed(edited_entry, edited_context)],
            now_unix=OBSERVED_AT + 91,
            ledger_path=ledger,
        )
        == []
    )

    alias, current_entry = attention_inbox.remote_attention_from_notification(
        edited_row
    ) or (None, None)
    assert alias == "apollo"
    assert current_entry is not None and current_entry["revision"] == 4

    machine = MachineRecord(
        alias="apollo",
        provider_ref="builtin@https",
        endpoint="https://fleet.example.test",
        credential_ref="fleet:apollo",
        pinned_installation_id=INSTALLATION_ID,
    )
    config = DispatchConfig(
        providers={
            "builtin@https": ProviderSettings(ref="builtin@https", enabled=True)
        },
        machines=(machine,),
        request_timeout_seconds=5.0,
    )
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    monkeypatch.setattr(attention, "load_dispatch_config", lambda: config)

    def submission_binding(name: str) -> Any:
        if name == "fleet_installation_identity_ensure":
            return lambda _home: {"record": {"installation_id": "source-install"}}
        if name == "fleet_attention_payload_fingerprint":
            return lambda _intent: {"schema_version": 1, "sha256": "a" * 64}
        if name == "fleet_validate_attention_request":
            return lambda request: request
        raise AssertionError(f"unexpected binding: {name}")

    monkeypatch.setattr(attention, "require_rust_binding", submission_binding)
    submitted: list[dict[str, Any]] = []

    class Facade:
        def resolve_attention_sync(
            self, _alias: str, request: dict[str, Any], **_kwargs: Any
        ) -> dict[str, Any]:
            submitted.append(request)
            return {
                "hosts": [
                    {
                        "payload": {
                            "decision": "accept_new",
                            "reason": "unseen_in_window",
                            "receipt": {
                                "state": "settled",
                                "outcome": "applied",
                                "message": "Approved on apollo",
                            },
                        }
                    }
                ]
            }

    monkeypatch.setattr(attention, "build_federation_facade", lambda: Facade())
    result = attention.submit_remote_attention_answer(
        "apollo",
        {
            "kind": "gate",
            "request_key": current_entry["request_key"],
            "observed_revision": current_entry["revision"],
            "selected_option_ids": ["launch"],
        },
        operation_id="acceptance-latest-revision",
    )
    assert result.outcome == "applied"
    assert submitted[0]["intent"]["observed_revision"] == 4
