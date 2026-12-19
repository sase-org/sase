"""Bridge command and attention context tests."""

from __future__ import annotations

import json
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sase.integrations.mobile_notifications import (
    MobileGateActionResult,
    handle_mobile_notification_bridge,
    read_mobile_attention_context_facts,
)
from tests._mobile_notifications_bridge_fixtures import (
    notification,
    notification_snapshot,
)


def test_mobile_notification_bridge_forwards_gate_selection_unchanged() -> None:
    stdin = StringIO(
        '{"schema_version":4,"prefix":"mobile-c",'
        '"selected_option_ids":["approve","audit"],'
        '"feedback":"Approved from mobile"}'
    )
    stdout = StringIO()
    stderr = StringIO()
    args = SimpleNamespace(mobile_notification_bridge_subcommand="gate-action")
    expected = MobileGateActionResult(
        prefix="mobile-c",
        notification_id="mobile-custom-row",
        action_kind="custom_gate",
        response_file="response.json",
        response_json={"selected_option_ids": ["approve", "audit"]},
        message="Gate resolved",
    )

    with patch(
        "sase.integrations.mobile_notifications.execute_mobile_gate_action",
        return_value=expected,
    ) as execute:
        exit_code = handle_mobile_notification_bridge(
            args,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )

    assert exit_code == 0
    execute.assert_called_once_with(
        "mobile-c",
        ["approve", "audit"],
        feedback="Approved from mobile",
        option_inputs=None,
        expected_gate_id=None,
        expected_version=None,
    )
    assert json.loads(stdout.getvalue())["response_json"] == {
        "selected_option_ids": ["approve", "audit"]
    }
    assert stderr.getvalue() == ""


def test_mobile_attention_context_reads_only_verified_owner_facts(
    tmp_path: Path,
) -> None:
    row = notification(
        "attention-request-1",
        "2026-05-06T13:00:00+00:00",
        action="TaskTriage",
        action_data={"gate_title": "Review task"},
    )
    request_key = {
        "schema_version": 1,
        "origin_installation_id": "owner-installation",
        "request_id": row.id,
        "pending_action_prefix": row.id[:8],
    }
    envelope = {
        "schema_version": 2,
        "kind": "TaskTriage",
        "payload": {
            "title": "Verified title",
            "description": "Authored description",
            "notes": ["first note", "second note"],
        },
    }
    with (
        patch(
            "sase.notifications.store.read_current_notification_snapshot",
            return_value=notification_snapshot([row]),
        ),
        patch(
            "sase.notifications.pending_actions.read_pending_action_store",
            return_value=object(),
        ),
        patch(
            "sase.notifications.pending_actions.action_state_for_notification",
            return_value="available",
        ) as action_state,
        patch(
            "sase.notification_gates.paths.resolve_action_bundle",
            return_value=SimpleNamespace(root=tmp_path),
        ) as resolve_bundle,
        patch(
            "sase.notification_gates.hashing.load_and_verify_bundle",
            return_value=(envelope, SimpleNamespace(action="TaskTriage")),
        ) as verify_bundle,
    ):
        facts = read_mobile_attention_context_facts(
            {
                "items": [
                    {"request_key": request_key, "raw_revision": 17},
                    {
                        "request_key": {
                            **request_key,
                            "request_id": "missing-request",
                        },
                        "raw_revision": 18,
                    },
                ]
            }
        )

    assert facts == [
        {
            "schema_version": 1,
            "request_key": request_key,
            "raw_revision": 17,
            "source_action": "TaskTriage",
            "title": "Verified title",
            "authored_description": "Authored description",
            "authored_notes": "first note\nsecond note",
            "envelope": envelope,
        }
    ]
    action_state.assert_called_once()
    resolve_bundle.assert_called_once_with("TaskTriage", row.action_data)
    verify_bundle.assert_called_once_with(tmp_path)


def test_mobile_notification_bridge_exposes_attention_context_operation() -> None:
    stdin = StringIO('{"schema_version":1,"items":[]}')
    stdout = StringIO()
    stderr = StringIO()
    args = SimpleNamespace(mobile_notification_bridge_subcommand="attention-context")

    with patch(
        "sase.integrations.mobile_notifications.read_mobile_attention_context_facts",
        return_value=[],
    ) as read_facts:
        exit_code = handle_mobile_notification_bridge(
            args,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )

    assert exit_code == 0
    read_facts.assert_called_once_with({"schema_version": 1, "items": []})
    assert json.loads(stdout.getvalue()) == {"schema_version": 1, "facts": []}
    assert stderr.getvalue() == ""
