"""Gate identity, TTY, and state guard tests for the mobile notification bridge."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from sase.integrations.mobile_notifications import (
    MobileGateActionError,
    execute_mobile_gate_action,
)
from sase.notification_gates.durability import request_sha256
from sase.notification_gates.hashing import load_and_verify_bundle
from sase.notification_gates.service import create_gate
from sase.notifications.store import load_notifications
from tests._mobile_notifications_bridge_fixtures import notification_snapshot


def _echo_command() -> str:
    return (
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "print(json.dumps({'value': json.load(sys.stdin)}))\n"
    )


def test_execute_mobile_gate_action_rejects_mismatched_gate_id_before_execution() -> (
    None
):
    gate = create_gate(
        {
            "schema_version": 3,
            "kind": "custom",
            "request_id": "mobile-stale-gate-id",
            "producer": {"agent": "test"},
            "payload": {},
            "presentation": {
                "icon": "📱",
                "title": "Stale gate id",
                "notes": ["Verify the selected action is current."],
            },
            "query": "approve",
            "primary_branch": ["approve"],
            "options": [
                {
                    "id": "approve",
                    "label": "Approve",
                    "command": {"argv": ["commands/approve"]},
                }
            ],
            "resources": [
                {
                    "path": "commands/approve",
                    "role": "command",
                    "content": _echo_command(),
                }
            ],
        }
    )
    notification = load_notifications()[0]

    with (
        patch(
            "sase.integrations._mobile_notification_snapshot.read_current_notification_snapshot",
            return_value=notification_snapshot([notification]),
        ),
        patch("sase.notifications.pending_actions.resolve_prefix") as resolve,
    ):
        resolve.return_value = SimpleNamespace(
            notification_id=notification.id,
            prefix="mobile-s",
            prefix_len=8,
            resolution="unique_prefix",
        )
        with pytest.raises(MobileGateActionError) as exc_info:
            execute_mobile_gate_action(
                "mobile-s", ["approve"], expected_gate_id="different-gate"
            )

    assert exc_info.value.code == "gone_stale"
    assert exc_info.value.target == "expected_gate_id"
    assert not gate.response_path.exists()


def test_execute_mobile_gate_action_rejects_rehashed_stale_version_before_execution() -> (
    None
):
    gate = create_gate(
        {
            "schema_version": 3,
            "kind": "custom",
            "request_id": "mobile-stale-gate-version",
            "producer": {"agent": "test"},
            "payload": {},
            "presentation": {
                "icon": "📱",
                "title": "Original gate",
                "notes": ["Verify the selected action is current."],
            },
            "query": "approve",
            "primary_branch": ["approve"],
            "options": [
                {
                    "id": "approve",
                    "label": "Approve",
                    "command": {"argv": ["commands/approve"]},
                }
            ],
            "resources": [
                {
                    "path": "commands/approve",
                    "role": "command",
                    "content": _echo_command(),
                }
            ],
        }
    )
    old_envelope, _adapter = load_and_verify_bundle(gate.bundle_path)
    request_path = gate.bundle_path / "request.json"
    changed_envelope = json.loads(request_path.read_text(encoding="utf-8"))
    changed_envelope["presentation"]["title"] = "Edited gate"
    changed_envelope["hashes"]["request"] = request_sha256(changed_envelope)
    request_path.write_text(json.dumps(changed_envelope), encoding="utf-8")
    notification = load_notifications()[0]

    with (
        patch(
            "sase.integrations._mobile_notification_snapshot.read_current_notification_snapshot",
            return_value=notification_snapshot([notification]),
        ),
        patch("sase.notifications.pending_actions.resolve_prefix") as resolve,
    ):
        resolve.return_value = SimpleNamespace(
            notification_id=notification.id,
            prefix="mobile-s",
            prefix_len=8,
            resolution="unique_prefix",
        )
        with pytest.raises(MobileGateActionError) as exc_info:
            execute_mobile_gate_action(
                "mobile-s",
                ["approve"],
                expected_version=(
                    f"v{old_envelope['schema_version']}:"
                    f"{old_envelope['hashes']['request']}"
                ),
            )

    assert exc_info.value.code == "gone_stale"
    assert exc_info.value.target == "expected_version"
    assert not gate.response_path.exists()


def test_execute_mobile_gate_action_refuses_requires_tty_option() -> None:
    gate = create_gate(
        {
            "schema_version": 3,
            "kind": "custom",
            "request_id": "mobile-requires-tty",
            "producer": {"agent": "test"},
            "payload": {},
            "presentation": {
                "icon": "📱",
                "title": "Local terminal required",
                "notes": ["This choice requires a local terminal."],
            },
            "query": "approve",
            "primary_branch": ["approve"],
            "options": [
                {
                    "id": "approve",
                    "label": "Approve",
                    "requires_tty": True,
                    "command": {"argv": ["commands/approve"]},
                }
            ],
            "resources": [
                {
                    "path": "commands/approve",
                    "role": "command",
                    "content": _echo_command(),
                }
            ],
        }
    )
    notification = load_notifications()[0]

    with (
        patch(
            "sase.integrations._mobile_notification_snapshot.read_current_notification_snapshot",
            return_value=notification_snapshot([notification]),
        ),
        patch("sase.notifications.pending_actions.resolve_prefix") as resolve,
    ):
        resolve.return_value = SimpleNamespace(
            notification_id=notification.id,
            prefix="mobile-r",
            prefix_len=8,
            resolution="unique_prefix",
        )
        with pytest.raises(MobileGateActionError) as exc_info:
            execute_mobile_gate_action("mobile-r", ["approve"])

    assert exc_info.value.code == "unsupported_action"
    assert exc_info.value.target == "approve"
    assert not gate.response_path.exists()


@pytest.mark.parametrize(
    ("action_state", "expected_code"),
    [
        ("already_handled", "conflict_already_handled"),
        ("stale", "gone_stale"),
    ],
)
def test_execute_mobile_gate_action_rejects_handled_or_stale_notification(
    action_state: str,
    expected_code: str,
) -> None:
    notification = SimpleNamespace(
        id="mobile-terminal-row",
        action="CustomGate",
        action_state=action_state,
    )
    with (
        patch("sase.notifications.pending_actions.resolve_prefix") as resolve,
        patch(
            "sase.integrations._mobile_notification_actions.resolve_mobile_notification_detail",
            return_value=notification,
        ),
    ):
        resolve.return_value = SimpleNamespace(
            notification_id=notification.id,
            prefix="mobile-t",
            prefix_len=8,
            resolution="unique_prefix",
        )
        with pytest.raises(MobileGateActionError) as exc_info:
            execute_mobile_gate_action("mobile-t", ["approve"])

    assert exc_info.value.code == expected_code
