"""Gate execution tests for the mobile notification bridge."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sase.bead.model import SnoozeRecord
from sase.bead.snooze_gate import create_bead_snooze_gate
from sase.bead.task_gate import create_task_triage_gate
from sase.integrations.mobile_notifications import (
    execute_mobile_gate_action,
    execute_mobile_question_action,
)
from sase.notification_gates.service import create_gate
from sase.notifications.store import load_notifications
from sase.user_question_actions import user_question_gate_spec
from tests._mobile_notifications_bridge_fixtures import notification_snapshot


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
            "mobile-q", "answer", selected_option_id="fast"
        )

    assert result.response_file == "response.json"
    assert result.action_kind == "user_question"
    assert result.response_json["selected_option_ids"] == ["submit"]
    assert result.response_json["option_results"][0]["result"]["answers"][0][
        "selected"
    ] == ["Fast"]
    assert result.response_json["feedback"] is None
    assert gate.response_path.is_file()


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
