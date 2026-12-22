"""Live monitor follow-up receipts keep wait aggregates from false alerts.

Pytest collects the focused ``test_monitor_wait_dependency_live_receipt_*``
modules directly; this facade preserves the original module path for callers
that import its public names.
"""

from __future__ import annotations

from tests._monitor_wait_dependency_live_receipt_helpers import FOLLOWUP
from tests.test_monitor_wait_dependency_live_receipt_aggregates import (
    test_failed_starter_with_live_receipt_is_not_failed,
    test_live_receipt_suppresses_failed_monitor_alerts,
    test_monitor_parented_to_another_turn_leaves_unrelated_failure,
    test_nested_agent_session_turn_scan_record_is_inflight,
    test_pinned_turn_fork_releases_while_session_and_name_wait,
    test_successful_members_with_booting_successor_stay_unresolved,
    test_unrelated_clan_generation_is_not_inflight,
    test_unrelated_failed_clan_sibling_still_fails,
)
from tests.test_monitor_wait_dependency_live_receipt_probes import (
    test_already_present_successor_skips_receipt_probe,
    test_index_build_does_not_probe_receipts,
    test_inflight_helper_skips_remote_and_unrelated,
    test_receipts_are_cached_and_liveness_is_rechecked,
    test_unproven_receipt_leaves_failed_monitor_reportable,
)
from tests.test_monitor_wait_dependency_live_receipt_receivers import (
    test_hood_cutoff_before_the_receiver_keeps_the_blocker,
    test_indexed_failed_successor_is_the_blocker,
    test_receiver_indexed_outside_the_entity_does_not_suppress,
    test_stale_published_receiver_suppresses_alert,
    test_stale_published_wrong_session_does_not_suppress,
    test_waiter_self_exclusion_skips_the_receipt,
)
from tests.test_monitor_wait_dependency_live_receipt_wait_checks import (
    test_direct_turn_target_keeps_the_failed_monitor,
    test_fork_waiter_does_not_write_ready_while_followup_boots,
    test_session_root_wait_for_artifacts_stays_quiet_through_boot,
    test_session_root_without_proof_alerts_on_failed_root,
    test_wait_checks_reproduces_slow_bootstrap_incident,
)

__test__ = False

__all__ = [
    "FOLLOWUP",
    "test_already_present_successor_skips_receipt_probe",
    "test_direct_turn_target_keeps_the_failed_monitor",
    "test_failed_starter_with_live_receipt_is_not_failed",
    "test_fork_waiter_does_not_write_ready_while_followup_boots",
    "test_hood_cutoff_before_the_receiver_keeps_the_blocker",
    "test_index_build_does_not_probe_receipts",
    "test_indexed_failed_successor_is_the_blocker",
    "test_inflight_helper_skips_remote_and_unrelated",
    "test_live_receipt_suppresses_failed_monitor_alerts",
    "test_monitor_parented_to_another_turn_leaves_unrelated_failure",
    "test_nested_agent_session_turn_scan_record_is_inflight",
    "test_pinned_turn_fork_releases_while_session_and_name_wait",
    "test_receipts_are_cached_and_liveness_is_rechecked",
    "test_receiver_indexed_outside_the_entity_does_not_suppress",
    "test_session_root_wait_for_artifacts_stays_quiet_through_boot",
    "test_session_root_without_proof_alerts_on_failed_root",
    "test_stale_published_receiver_suppresses_alert",
    "test_stale_published_wrong_session_does_not_suppress",
    "test_successful_members_with_booting_successor_stay_unresolved",
    "test_unproven_receipt_leaves_failed_monitor_reportable",
    "test_unrelated_clan_generation_is_not_inflight",
    "test_unrelated_failed_clan_sibling_still_fails",
    "test_wait_checks_reproduces_slow_bootstrap_incident",
    "test_waiter_self_exclusion_skips_the_receipt",
]
