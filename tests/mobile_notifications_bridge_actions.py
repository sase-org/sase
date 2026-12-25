"""Gate execution tests for the mobile notification bridge.

The tests are grouped in companion modules while this module remains the
public import path.
"""

from __future__ import annotations

from tests._mobile_notifications_bridge_actions_gates import (
    test_execute_mobile_bead_snooze_returns_the_woken_task_to_triage,
    test_execute_mobile_gate_action_delivers_the_note_to_declaring_options,
    test_execute_mobile_gate_action_uses_selected_options_unchanged,
    test_execute_mobile_task_triage_reports_registered_action_kind,
)
from tests._mobile_notifications_bridge_actions_guards import (
    test_execute_mobile_gate_action_refuses_requires_tty_option,
    test_execute_mobile_gate_action_rejects_handled_or_stale_notification,
    test_execute_mobile_gate_action_rejects_mismatched_gate_id_before_execution,
    test_execute_mobile_gate_action_rejects_rehashed_stale_version_before_execution,
)
from tests._mobile_notifications_bridge_actions_questions import (
    test_execute_mobile_question_action_rejects_changed_legacy_question_file,
    test_execute_mobile_question_action_rejects_stale_identity_before_answer,
    test_execute_mobile_question_action_uses_neutral_gate_executor,
    test_execute_mobile_question_action_uses_notification_and_question_file_hash,
)

__all__ = [
    "test_execute_mobile_bead_snooze_returns_the_woken_task_to_triage",
    "test_execute_mobile_gate_action_delivers_the_note_to_declaring_options",
    "test_execute_mobile_gate_action_refuses_requires_tty_option",
    "test_execute_mobile_gate_action_rejects_handled_or_stale_notification",
    "test_execute_mobile_gate_action_rejects_mismatched_gate_id_before_execution",
    "test_execute_mobile_gate_action_rejects_rehashed_stale_version_before_execution",
    "test_execute_mobile_gate_action_uses_selected_options_unchanged",
    "test_execute_mobile_question_action_rejects_changed_legacy_question_file",
    "test_execute_mobile_question_action_rejects_stale_identity_before_answer",
    "test_execute_mobile_question_action_uses_neutral_gate_executor",
    "test_execute_mobile_question_action_uses_notification_and_question_file_hash",
    "test_execute_mobile_task_triage_reports_registered_action_kind",
]
