"""Public import facade for host-completion lookup tests.

Pytest collects the focused modules directly; this facade preserves the original
module path for callers that import the public test functions.
"""

from __future__ import annotations

from tests.test_host_completion_live_project import (
    test_lookup_real_verdict_recognizes_live_project_and_successor_without_running_marker,
)
from tests.test_host_completion_lookup import (
    test_lookup_degrades_named_lookup_errors_to_unknown,
    test_lookup_exposes_each_core_verdict,
    test_lookup_exposes_pending_gate_identity_only_while_needs_you,
    test_lookup_leaves_pending_gate_identity_empty_when_core_has_no_gate_turn,
    test_lookup_passes_full_session_records_to_the_core_binding,
    test_lookup_populates_waiting_boolean_from_verdict,
    test_lookup_returns_none_when_the_named_agent_is_absent,
    test_lookup_returns_unknown_when_index_source_is_not_reconciled,
    test_lookup_returns_unknown_when_session_history_is_incomplete,
)
from tests.test_host_completion_recovery import (
    test_recovery_collector_exception_is_unknown_without_changing_verdict,
    test_recovery_state_demotes_pending_when_no_recovery_will_act,
    test_settled_host_completion_reports_pending_strand_recovery_without_writing,
)
from tests.test_host_completion_research import (
    test_lookup_research_clan_tracks_members_waiting_and_fail_closed,
    test_lookup_research_report_accepts_only_explicit_canonical_reports,
)

__test__ = False

__all__ = [
    "test_lookup_degrades_named_lookup_errors_to_unknown",
    "test_lookup_exposes_each_core_verdict",
    "test_lookup_exposes_pending_gate_identity_only_while_needs_you",
    "test_lookup_leaves_pending_gate_identity_empty_when_core_has_no_gate_turn",
    "test_lookup_passes_full_session_records_to_the_core_binding",
    "test_lookup_populates_waiting_boolean_from_verdict",
    "test_lookup_real_verdict_recognizes_live_project_and_successor_without_running_marker",
    "test_lookup_research_clan_tracks_members_waiting_and_fail_closed",
    "test_lookup_research_report_accepts_only_explicit_canonical_reports",
    "test_lookup_returns_none_when_the_named_agent_is_absent",
    "test_lookup_returns_unknown_when_index_source_is_not_reconciled",
    "test_lookup_returns_unknown_when_session_history_is_incomplete",
    "test_recovery_collector_exception_is_unknown_without_changing_verdict",
    "test_recovery_state_demotes_pending_when_no_recovery_will_act",
    "test_settled_host_completion_reports_pending_strand_recovery_without_writing",
]
