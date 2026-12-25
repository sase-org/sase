"""Session members compose successor names on their session, not on themselves.

A turn launched as its own process into an existing session (a plan-approval
coder ``<session>--code``, for example) carries its full member name as
``AgentExecContext.agent_name``. Every new turn it creates must still be named
``<session>--<suffix>`` and attach to the session root.

Pytest collects the focused ``test_session_member_successor_names_*`` modules
directly; this facade preserves the original module path for callers that
import the public names.
"""

from __future__ import annotations

from tests.axe.test_session_member_successor_names_delivery import (
    test_inprocess_successor_of_suffixed_followup_clears_delivery_and_stages,
)
from tests.axe.test_session_member_successor_names_pipe import (
    test_member_named_pipe_attaches_to_its_session_root,
    test_member_unnamed_pipe_allocates_the_next_session_number,
    test_previewed_name_lost_before_adoption_is_numbered,
)
from tests.axe.test_session_member_successor_names_plan_gate import (
    test_member_planner_plan_gate_records_its_real_name,
    test_plan_gate_followup_rebuilds_the_member_planner_name,
    test_root_planner_plan_gate_keeps_the_planner_suffix,
)
from tests.axe.test_session_member_successor_names_resolution import (
    test_absent_parent_that_is_a_member_names_its_session,
    test_absent_parent_without_a_member_record_keeps_the_plain_error,
    test_exec_names_follow_the_loop_session,
    test_exec_names_without_an_agent_name_are_none,
    test_exec_turn_name_uses_the_current_role_once_the_loop_moved_on,
)
from tests.axe.test_session_member_successor_names_successors import (
    test_in_process_member_check_composes_on_the_session,
    test_member_final_done_name_composes_on_the_session,
    test_member_inprocess_successor_promotes_with_the_session_name,
    test_member_staged_successor_identity_composes_on_the_session,
    test_promoting_a_member_with_its_session_name_is_a_no_op,
)

__test__ = False

__all__ = [
    "test_absent_parent_that_is_a_member_names_its_session",
    "test_absent_parent_without_a_member_record_keeps_the_plain_error",
    "test_exec_names_follow_the_loop_session",
    "test_exec_names_without_an_agent_name_are_none",
    "test_exec_turn_name_uses_the_current_role_once_the_loop_moved_on",
    "test_in_process_member_check_composes_on_the_session",
    "test_inprocess_successor_of_suffixed_followup_clears_delivery_and_stages",
    "test_member_final_done_name_composes_on_the_session",
    "test_member_inprocess_successor_promotes_with_the_session_name",
    "test_member_named_pipe_attaches_to_its_session_root",
    "test_member_planner_plan_gate_records_its_real_name",
    "test_member_staged_successor_identity_composes_on_the_session",
    "test_member_unnamed_pipe_allocates_the_next_session_number",
    "test_plan_gate_followup_rebuilds_the_member_planner_name",
    "test_previewed_name_lost_before_adoption_is_numbered",
    "test_promoting_a_member_with_its_session_name_is_a_no_op",
    "test_root_planner_plan_gate_keeps_the_planner_suffix",
]
