"""Gate execution tests for the mobile notification bridge."""

from __future__ import annotations

import json
import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from sase.bead.model import SnoozeRecord
from sase.bead.snooze_gate import create_bead_snooze_gate
from sase.bead.task_gate import create_task_triage_gate
from sase.integrations.mobile_notifications import (
    MobileGateActionError,
    execute_mobile_gate_action,
    execute_mobile_question_action,
)
from sase.notification_gates.durability import request_sha256
from sase.notification_gates.hashing import load_and_verify_bundle
from sase.notification_gates.service import create_gate
from sase.notifications.store import load_notifications
from sase.user_question_actions import user_question_gate_spec
from tests._mobile_notifications_bridge_fixtures import notification_snapshot


def _echo_command() -> str:
    return (
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "print(json.dumps({'value': json.load(sys.stdin)}))\n"
    )


def test_execute_mobile_question_action_uses_neutral_gate_executor() -> None:
    gate = create_gate(
        user_question_gate_spec(
            [
                {
                    "question": "Which path?",
                    "options": [{"id": "fast", "label": "Fast"}],
                }
            ],
            session_id="mobile-question",
        )
    )
    notification = load_notifications()[0]
    envelope, _adapter = load_and_verify_bundle(gate.bundle_path)

    with (
        patch(
            "sase.integrations._mobile_notification_snapshot.read_current_notification_snapshot",
            return_value=notification_snapshot([notification]),
        ),
        patch("sase.notifications.pending_actions.resolve_prefix") as resolve,
    ):
        resolve.return_value = SimpleNamespace(
            notification_id=notification.id,
            prefix="mobile-q",
            prefix_len=8,
            resolution="unique_prefix",
        )
        result = execute_mobile_question_action(
            "mobile-q",
            "answer",
            selected_option_id="fast",
            expected_gate_id=envelope["request_id"],
            expected_version=(
                f"v{envelope['schema_version']}:{envelope['hashes']['request']}"
            ),
        )

    assert result.response_file == "response.json"
    assert result.action_kind == "user_question"
    assert result.response_json["selected_option_ids"] == ["submit"]
    assert result.response_json["option_results"][0]["result"]["answers"][0][
        "selected"
    ] == ["Fast"]
    assert result.response_json["feedback"] is None
    assert gate.response_path.is_file()


@pytest.mark.parametrize(
    ("identity_field", "identity_value", "identity_target"),
    [
        ("expected_gate_id", "edited-gate", "expected_gate_id"),
        ("expected_version", "v3:old-hash", "expected_version"),
    ],
)
def test_execute_mobile_question_action_rejects_stale_identity_before_answer(
    identity_field: str,
    identity_value: str,
    identity_target: str,
) -> None:
    gate = create_gate(
        user_question_gate_spec(
            [
                {
                    "question": "Which path?",
                    "options": [{"id": "fast", "label": "Fast"}],
                }
            ],
            session_id="mobile-question-stale",
        )
    )
    notification = load_notifications()[0]
    expected = {identity_field: identity_value}

    with (
        patch(
            "sase.integrations._mobile_notification_snapshot.read_current_notification_snapshot",
            return_value=notification_snapshot([notification]),
        ),
        patch("sase.notifications.pending_actions.resolve_prefix") as resolve,
    ):
        resolve.return_value = SimpleNamespace(
            notification_id=notification.id,
            prefix="mobile-q",
            prefix_len=8,
            resolution="unique_prefix",
        )
        with pytest.raises(MobileGateActionError) as exc_info:
            execute_mobile_question_action(
                "mobile-q", "answer", selected_option_id="fast", **expected
            )

    assert exc_info.value.code == "gone_stale"
    assert exc_info.value.target == identity_target
    assert not gate.response_path.exists()


def test_execute_mobile_question_action_uses_notification_and_question_file_hash(
    tmp_path: Path,
) -> None:
    question_bytes = b'{"questions":[{"question":"Which path?"}]}'
    (tmp_path / "question_request.json").write_bytes(question_bytes)
    notification = SimpleNamespace(
        id="mobile-question-notification",
        action="UserQuestion",
        action_state="available",
        host_action_data={"response_dir": str(tmp_path)},
    )
    response = SimpleNamespace(
        response_file="question_response.json",
        response_json={"answers": []},
        message="Question answered",
    )
    with (
        patch(
            "sase.integrations._mobile_notification_actions.resolve_mobile_notification_detail",
            return_value=notification,
        ),
        patch("sase.notifications.pending_actions.resolve_prefix") as resolve,
        patch(
            "sase.user_question_actions.read_user_question_request",
            return_value={
                "questions": [
                    {
                        "question": "Which path?",
                        "options": [{"id": "fast", "label": "Fast"}],
                    }
                ]
            },
        ),
        patch(
            "sase.user_question_actions.execute_user_question_response",
            return_value=response,
        ) as execute,
    ):
        resolve.return_value = SimpleNamespace(
            notification_id=notification.id,
            prefix="mobile-q",
            prefix_len=8,
            resolution="unique_prefix",
        )
        result = execute_mobile_question_action(
            "mobile-q",
            "answer",
            selected_option_id="fast",
            expected_gate_id=notification.id,
            expected_version=f"q1:{hashlib.sha256(question_bytes).hexdigest()}",
        )

    assert result.action_kind == "user_question"
    execute.assert_called_once()


def test_execute_mobile_question_action_rejects_changed_legacy_question_file(
    tmp_path: Path,
) -> None:
    old_question_bytes = b'{"questions":[{"question":"Original?"}]}'
    (tmp_path / "question_request.json").write_bytes(
        b'{"questions":[{"question":"Edited?"}]}'
    )
    notification = SimpleNamespace(
        id="mobile-question-notification",
        action="UserQuestion",
        action_state="available",
        host_action_data={"response_dir": str(tmp_path)},
    )
    with (
        patch(
            "sase.integrations._mobile_notification_actions.resolve_mobile_notification_detail",
            return_value=notification,
        ),
        patch("sase.notifications.pending_actions.resolve_prefix") as resolve,
        patch(
            "sase.user_question_actions.read_user_question_request",
            return_value={
                "questions": [
                    {
                        "question": "Which path?",
                        "options": [{"id": "fast", "label": "Fast"}],
                    }
                ]
            },
        ),
        patch("sase.user_question_actions.execute_user_question_response") as execute,
    ):
        resolve.return_value = SimpleNamespace(
            notification_id=notification.id,
            prefix="mobile-q",
            prefix_len=8,
            resolution="unique_prefix",
        )
        with pytest.raises(MobileGateActionError) as exc_info:
            execute_mobile_question_action(
                "mobile-q",
                "answer",
                selected_option_id="fast",
                expected_gate_id=notification.id,
                expected_version=(
                    f"q1:{hashlib.sha256(old_question_bytes).hexdigest()}"
                ),
            )

    assert exc_info.value.code == "gone_stale"
    assert exc_info.value.target == "expected_version"
    execute.assert_not_called()


def test_execute_mobile_gate_action_uses_selected_options_unchanged() -> None:
    command = (
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "value = json.load(sys.stdin)\n"
        "print(json.dumps({'value': value}))\n"
    )
    gate = create_gate(
        {
            "schema_version": 3,
            "kind": "custom",
            "request_id": "mobile-custom",
            "producer": {"agent": "test"},
            "payload": {},
            "presentation": {
                "icon": "📱",
                "title": "Confirm mobile action",
                "notes": ["Confirm mobile action"],
            },
            "query": "(approve AND audit)",
            "primary_branch": ["approve", "audit"],
            "options": [
                {
                    "id": "approve",
                    "label": "Approve",
                    "feedback": "required",
                    "command": {"argv": ["commands/approve"]},
                },
                {
                    "id": "audit",
                    "label": "Audit",
                    "command": {"argv": ["commands/audit"]},
                },
            ],
            "groups": [
                {
                    "options": ["approve", "audit"],
                    "label": "Approve and audit",
                }
            ],
            "resources": [
                {
                    "path": "commands/approve",
                    "role": "command",
                    "content": command,
                },
                {
                    "path": "commands/audit",
                    "role": "command",
                    "content": command,
                },
            ],
        }
    )
    notification = load_notifications()[0]
    envelope, _adapter = load_and_verify_bundle(gate.bundle_path)

    with (
        patch(
            "sase.integrations._mobile_notification_snapshot.read_current_notification_snapshot",
            return_value=notification_snapshot([notification]),
        ),
        patch("sase.notifications.pending_actions.resolve_prefix") as resolve,
    ):
        resolve.return_value = SimpleNamespace(
            notification_id=notification.id,
            prefix="mobile-c",
            prefix_len=8,
            resolution="unique_prefix",
        )
        result = execute_mobile_gate_action(
            "mobile-c",
            ["approve", "audit"],
            feedback="Approved from mobile",
            expected_gate_id=envelope["request_id"],
            expected_version=(
                f"v{envelope['schema_version']}:{envelope['hashes']['request']}"
            ),
        )

    assert result.response_file == "response.json"
    assert result.action_kind == "custom_gate"
    assert result.response_json["selected_option_ids"] == ["approve", "audit"]
    assert result.response_json["feedback"] == "Approved from mobile"
    assert result.response_json["option_results"] == [
        {"id": "approve", "result": {"value": {}}},
        {"id": "audit", "result": {"value": {}}},
    ]
    assert gate.response_path.is_file()
    assert load_notifications(include_dismissed=True)[0].dismissed is True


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


def test_execute_mobile_gate_action_delivers_the_note_to_declaring_options() -> None:
    """The note reaches a declaring command regardless of the option's id.

    The bridge used to copy it only when the literal option id ``feedback``
    was selected, which no other surface agreed with.
    """
    command = (
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "print(json.dumps({'value': json.load(sys.stdin)}))\n"
    )
    gate = create_gate(
        {
            "schema_version": 3,
            "kind": "custom",
            "request_id": "mobile-note",
            "producer": {"agent": "test"},
            "payload": {},
            "presentation": {
                "icon": "📱",
                "title": "Confirm mobile action",
                "notes": ["Confirm mobile action"],
            },
            "query": "approve",
            "primary_branch": ["approve"],
            "options": [
                {
                    "id": "approve",
                    "label": "Approve",
                    "feedback": "optional",
                    "command": {"argv": ["commands/approve"]},
                    "input_schema": {
                        "type": "object",
                        "properties": {"feedback": {"type": "string"}},
                        "additionalProperties": False,
                    },
                },
            ],
            "resources": [
                {
                    "path": "commands/approve",
                    "role": "command",
                    "content": command,
                },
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
            prefix="mobile-n",
            prefix_len=8,
            resolution="unique_prefix",
        )
        result = execute_mobile_gate_action(
            "mobile-n",
            ["approve"],
            feedback="Approved from mobile",
        )

    assert result.response_json["option_results"] == [
        {"id": "approve", "result": {"value": {"feedback": "Approved from mobile"}}}
    ]
    assert gate.response_path.is_file()


def test_execute_mobile_task_triage_reports_registered_action_kind(
    gate_home: Path,
) -> None:
    del gate_home
    gate = create_task_triage_gate(
        request_id="mobile-task-triage",
        bead_id="sase-task.1",
        project="sase",
        title="Review mobile follow-up",
    )
    notification = load_notifications()[0]
    task = SimpleNamespace(proc_id="mobile-task-123")

    with (
        patch(
            "sase.integrations._mobile_notification_snapshot.read_current_notification_snapshot",
            return_value=notification_snapshot([notification]),
        ),
        patch("sase.notifications.pending_actions.resolve_prefix") as resolve,
        patch(
            "sase.bead.task_launch.submit_task_launch_task",
            return_value=task,
        ) as submit,
    ):
        resolve.return_value = SimpleNamespace(
            notification_id=notification.id,
            prefix="mobile-t",
            prefix_len=8,
            resolution="unique_prefix",
        )
        result = execute_mobile_gate_action(
            "mobile-t",
            ["launch"],
            feedback="Keep the shim.",
        )

    assert result.action_kind == "task_triage"
    assert result.response_json["selected_option_ids"] == ["launch"]
    assert result.response_json["task_launch_task_id"] == "mobile-task-123"
    submit.assert_called_once_with(
        "sase-task.1",
        project="sase",
        feedback="Keep the shim.",
        origin="api",
    )
    assert (
        json.loads(gate.response_path.read_text(encoding="utf-8"))[
            "task_launch_task_id"
        ]
        == "mobile-task-123"
    )


def test_execute_mobile_bead_snooze_returns_the_woken_task_to_triage(
    gate_home: Path,
) -> None:
    del gate_home
    snooze = SnoozeRecord(
        until="2099-01-04T09:00:00-05:00",
        snoozed_at="2026-08-01T09:00:00-04:00",
        snoozed_by="owner@example.com",
        reason="waiting on upstream",
    )
    create_bead_snooze_gate(
        request_id="mobile-bead-snooze",
        bead_id="sase-task.2",
        project="sase",
        title="Woken follow-up",
        snooze=snooze,
    )
    notification = load_notifications()[0]

    with (
        patch(
            "sase.integrations._mobile_notification_snapshot.read_current_notification_snapshot",
            return_value=notification_snapshot([notification]),
        ),
        patch("sase.notifications.pending_actions.resolve_prefix") as resolve,
        patch("sase.bead.snooze_gate.ready_bead_snooze") as ready,
    ):
        resolve.return_value = SimpleNamespace(
            notification_id=notification.id,
            prefix="mobile-b",
            prefix_len=8,
            resolution="unique_prefix",
        )
        result = execute_mobile_gate_action("mobile-b", ["ready"])

    assert result.action_kind == "bead_snooze"
    assert result.response_json["selected_option_ids"] == ["ready"]
    ready.assert_called_once()
