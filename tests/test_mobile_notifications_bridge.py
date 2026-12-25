"""Tests for the mobile notification host bridge.

The tests are grouped in companion modules while this module remains the
public test import path.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sase.bead.model import SnoozeRecord
from sase.bead.snooze_gate import create_bead_snooze_gate
from sase.bead.task_gate import create_task_triage_gate
from sase.integrations.mobile_notifications import (
    MobileGateActionResult,
    MobileNotificationBridgeRow,
    build_mobile_attachment_manifests,
    execute_mobile_gate_action,
    execute_mobile_question_action,
    handle_mobile_notification_bridge,
    read_mobile_attention_context_facts,
    read_mobile_notification_snapshot,
    resolve_mobile_notification_detail,
)
from sase.notification_gates.service import create_gate
from sase.notifications.models import Notification
from sase.notifications.store import load_notifications
from sase.user_question_actions import user_question_gate_spec
from tests.mobile_notifications_bridge_actions import (
    test_execute_mobile_bead_snooze_returns_the_woken_task_to_triage,
    test_execute_mobile_gate_action_delivers_the_note_to_declaring_options,
    test_execute_mobile_gate_action_uses_selected_options_unchanged,
    test_execute_mobile_question_action_uses_neutral_gate_executor,
    test_execute_mobile_task_triage_reports_registered_action_kind,
)
from tests.mobile_notifications_bridge_attention import (
    test_mobile_attention_context_reads_only_verified_owner_facts,
    test_mobile_notification_bridge_exposes_attention_context_operation,
    test_mobile_notification_bridge_forwards_gate_selection_unchanged,
)
from tests.mobile_notifications_bridge_reads import (
    test_mobile_bridge_builds_attachment_manifests,
    test_mobile_bridge_detail_builds_single_row_with_single_store_read,
    test_mobile_bridge_detail_finds_dismissed_silent_and_missing,
    test_mobile_bridge_filters_orders_and_preserves_counts,
    test_mobile_bridge_includes_hitl_path_typed_outputs,
    test_mobile_bridge_keeps_raw_host_paths_and_safe_display_paths,
    test_mobile_bridge_rejects_symlink_traversal_and_large_attachments,
    test_mobile_bridge_row_states_match_direct_lookup,
    test_mobile_bridge_snapshot_reads_store_once_including_legacy,
    test_mobile_bridge_uses_activity_cursor_for_ordering_and_newer_than,
)

__all__ = [
    "UTC",
    "MobileGateActionResult",
    "MobileNotificationBridgeRow",
    "Notification",
    "Path",
    "SimpleNamespace",
    "SnoozeRecord",
    "StringIO",
    "build_mobile_attachment_manifests",
    "create_bead_snooze_gate",
    "create_gate",
    "create_task_triage_gate",
    "datetime",
    "execute_mobile_gate_action",
    "execute_mobile_question_action",
    "handle_mobile_notification_bridge",
    "json",
    "load_notifications",
    "patch",
    "read_mobile_attention_context_facts",
    "read_mobile_notification_snapshot",
    "resolve_mobile_notification_detail",
    "test_execute_mobile_bead_snooze_returns_the_woken_task_to_triage",
    "test_execute_mobile_gate_action_delivers_the_note_to_declaring_options",
    "test_execute_mobile_gate_action_uses_selected_options_unchanged",
    "test_execute_mobile_question_action_uses_neutral_gate_executor",
    "test_execute_mobile_task_triage_reports_registered_action_kind",
    "test_mobile_attention_context_reads_only_verified_owner_facts",
    "test_mobile_bridge_builds_attachment_manifests",
    "test_mobile_bridge_detail_builds_single_row_with_single_store_read",
    "test_mobile_bridge_detail_finds_dismissed_silent_and_missing",
    "test_mobile_bridge_filters_orders_and_preserves_counts",
    "test_mobile_bridge_includes_hitl_path_typed_outputs",
    "test_mobile_bridge_keeps_raw_host_paths_and_safe_display_paths",
    "test_mobile_bridge_rejects_symlink_traversal_and_large_attachments",
    "test_mobile_bridge_row_states_match_direct_lookup",
    "test_mobile_bridge_snapshot_reads_store_once_including_legacy",
    "test_mobile_bridge_uses_activity_cursor_for_ordering_and_newer_than",
    "test_mobile_gate_action_kinds_cover_every_registered_gate",
    "test_mobile_notification_bridge_exposes_attention_context_operation",
    "test_mobile_notification_bridge_forwards_gate_selection_unchanged",
    "timedelta",
    "user_question_gate_spec",
]


def test_mobile_gate_action_kinds_cover_every_registered_gate() -> None:
    """Mobile must answer every gate kind the registry knows, questions aside.

    A hand-kept copy of this map is how a newly registered kind silently
    becomes "not a selectable gate" on the phone.
    """
    from sase.integrations._mobile_notification_actions import (
        _MOBILE_GATE_ACTION_KINDS,
    )
    from sase.notification_gates.adapters import (
        adapter_for_kind,
        registered_gate_kinds,
    )

    expected = {
        adapter.action: adapter.pending_action_kind
        for adapter in (adapter_for_kind(kind) for kind in registered_gate_kinds())
        if adapter.action != "UserQuestion"
    }

    assert _MOBILE_GATE_ACTION_KINDS == expected
    assert _MOBILE_GATE_ACTION_KINDS["BeadSnooze"] == "bead_snooze"
