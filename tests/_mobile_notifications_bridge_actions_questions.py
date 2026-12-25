"""Question action tests for the mobile notification bridge."""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from sase.integrations.mobile_notifications import (
    MobileGateActionError,
    execute_mobile_question_action,
)
from sase.notification_gates.hashing import load_and_verify_bundle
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
