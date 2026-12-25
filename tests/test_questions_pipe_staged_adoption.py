"""Compatibility exports for questions/pipe staged adoption tests.

The tests live in focused modules so pytest collects each test once. Existing callers
can continue importing the test functions from this module.
"""

from tests._questions_pipe_staged_adoption_helpers import PROVIDER_RESPONSE
from tests.test_questions_pipe_staged_adoption_carry import (
    test_dirty_questions_without_declaration_carries_then_followup_commits,
    test_pipe_successor_inherits_carried_work,
    test_questions_turn_commits_primary_and_carries_linked,
)
from tests.test_questions_pipe_staged_adoption_replay import (
    test_questions_adopter_records_gate_custodian_and_real_response,
    test_pipe_adopter_records_successor_custodian_and_real_response,
    test_pipe_receipt_replay_restores_same_successor_without_reallocating,
    test_pipe_replay_after_created_child_and_missing_receipt_reuses_identity,
    test_numbered_pipe_child_survives_a_crash_and_detached_delivery,
)

__all__ = [
    "PROVIDER_RESPONSE",
    "test_questions_adopter_records_gate_custodian_and_real_response",
    "test_pipe_adopter_records_successor_custodian_and_real_response",
    "test_pipe_receipt_replay_restores_same_successor_without_reallocating",
    "test_pipe_replay_after_created_child_and_missing_receipt_reuses_identity",
    "test_numbered_pipe_child_survives_a_crash_and_detached_delivery",
    "test_dirty_questions_without_declaration_carries_then_followup_commits",
    "test_pipe_successor_inherits_carried_work",
    "test_questions_turn_commits_primary_and_carries_linked",
]

# Keep this compatibility module from collecting re-exported tests a second time.
__test__ = False
