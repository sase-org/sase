"""Current-turn and lane-entry tests for sequential agent sessions.

Split facade: the tests now live in
``test_agent_session_members_current_turn``,
``test_agent_session_members_current_rollup``, and
``test_agent_session_members_current_rows``. This module re-exports the public
names so the original import path keeps working. It collects no tests itself.
"""

from __future__ import annotations

from tests.ace.tui.models.test_agent_session_members_current_rollup import (
    test_later_real_continuation_supersedes_failed_monitor_for_plan_root_fallback,
    test_plain_agent_session_root_mirrors_newest_failed_member,
    test_plan_root_fallback_keeps_done_starter_ahead_of_refused_monitor,
    test_plan_root_fallback_keeps_running_starter_ahead_of_refused_monitor,
    test_plan_root_with_loaded_main_step_uses_step_as_refused_monitor_starter,
    test_root_rollup_keeps_failed_bucket_when_followup_errored,
    test_root_rollup_keeps_monitor_failure_after_starter_stops,
    test_root_rollup_keeps_running_starter_when_monitor_stops_during_its_turn,
    test_root_rollup_maps_final_launched_monitor_to_running_lane,
    test_root_rollup_skips_failed_monitor_handed_to_later_continuation,
    test_root_rollup_skips_monitor_that_stopped_before_starter,
    test_running_loaded_main_step_remains_a_refused_monitor_starter,
)
from tests.ace.tui.models.test_agent_session_members_current_rows import (
    test_failed_turn_row_returns_agent_turn_with_newer_held_monitor,
    test_failed_turn_row_returns_last_failed_agent_turn,
    test_failed_turn_row_returns_none_for_clan_and_non_session,
    test_failed_turn_row_returns_none_when_bucket_not_failed,
    test_failed_turn_row_returns_none_when_only_container_failed,
    test_failed_turn_row_returns_none_when_turn_in_flight,
    test_failed_turn_row_skips_retried_turn,
    test_lone_running_monitor_row_returns_monitor_when_first_turn_is_done,
    test_lone_running_monitor_row_returns_none_for_clan_container,
    test_lone_running_monitor_row_returns_none_for_held_monitor,
    test_lone_running_monitor_row_returns_none_for_non_session_row,
    test_lone_running_monitor_row_returns_none_for_running_agent_turn,
    test_lone_running_monitor_row_returns_none_for_settled_monitor,
    test_lone_running_monitor_row_returns_none_when_agent_turn_still_in_flight,
    test_running_monitor_row_returns_nested_running_monitor,
    test_running_monitor_row_returns_none_for_agent_turn,
    test_running_monitor_row_returns_none_for_clan_container,
    test_running_monitor_row_returns_none_for_non_session_row,
    test_running_monitor_row_returns_none_for_settled_monitor,
)
from tests.ace.tui.models.test_agent_session_members_current_turn import (
    test_current_agent_session_turn_ignores_waiting_and_parallel_agent_sessions,
    test_current_agent_session_turn_returns_none_without_active_turn,
    test_current_agent_session_turn_selects_active_promoted_root,
    test_current_agent_session_turn_selects_later_serial_continuation,
    test_current_agent_session_turn_selects_nested_running_monitor,
    test_current_agent_session_turn_uses_newest_active_candidate_in_chain_order,
)

__test__ = False

__all__ = [
    "test_current_agent_session_turn_ignores_waiting_and_parallel_agent_sessions",
    "test_current_agent_session_turn_returns_none_without_active_turn",
    "test_current_agent_session_turn_selects_active_promoted_root",
    "test_current_agent_session_turn_selects_later_serial_continuation",
    "test_current_agent_session_turn_selects_nested_running_monitor",
    "test_current_agent_session_turn_uses_newest_active_candidate_in_chain_order",
    "test_plain_agent_session_root_mirrors_newest_failed_member",
    "test_root_rollup_keeps_running_starter_when_monitor_stops_during_its_turn",
    "test_root_rollup_keeps_monitor_failure_after_starter_stops",
    "test_root_rollup_skips_monitor_that_stopped_before_starter",
    "test_plan_root_fallback_keeps_done_starter_ahead_of_refused_monitor",
    "test_plan_root_fallback_keeps_running_starter_ahead_of_refused_monitor",
    "test_plan_root_with_loaded_main_step_uses_step_as_refused_monitor_starter",
    "test_running_loaded_main_step_remains_a_refused_monitor_starter",
    "test_later_real_continuation_supersedes_failed_monitor_for_plan_root_fallback",
    "test_root_rollup_keeps_failed_bucket_when_followup_errored",
    "test_root_rollup_maps_final_launched_monitor_to_running_lane",
    "test_root_rollup_skips_failed_monitor_handed_to_later_continuation",
    "test_running_monitor_row_returns_nested_running_monitor",
    "test_running_monitor_row_returns_none_for_agent_turn",
    "test_running_monitor_row_returns_none_for_settled_monitor",
    "test_running_monitor_row_returns_none_for_non_session_row",
    "test_running_monitor_row_returns_none_for_clan_container",
    "test_lone_running_monitor_row_returns_monitor_when_first_turn_is_done",
    "test_lone_running_monitor_row_returns_none_for_running_agent_turn",
    "test_lone_running_monitor_row_returns_none_for_settled_monitor",
    "test_lone_running_monitor_row_returns_none_for_held_monitor",
    "test_lone_running_monitor_row_returns_none_when_agent_turn_still_in_flight",
    "test_lone_running_monitor_row_returns_none_for_non_session_row",
    "test_lone_running_monitor_row_returns_none_for_clan_container",
    "test_failed_turn_row_returns_last_failed_agent_turn",
    "test_failed_turn_row_returns_agent_turn_with_newer_held_monitor",
    "test_failed_turn_row_skips_retried_turn",
    "test_failed_turn_row_returns_none_when_bucket_not_failed",
    "test_failed_turn_row_returns_none_when_turn_in_flight",
    "test_failed_turn_row_returns_none_when_only_container_failed",
    "test_failed_turn_row_returns_none_for_clan_and_non_session",
]
