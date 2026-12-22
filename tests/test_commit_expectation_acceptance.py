"""Cross-phase acceptance anchors for the expected-commit policy (epic sase-1yu).

Each test drives one anchor end to end: a real launch entry point builds the
child env, the runner's stamp helper writes ``commit_expectation``, the
finalize or monitor hook settles it, and the advisory, publication (one
notification and one bead note per assignment), CLI line, and TUI view all
read the result. A regression in any phase's hand-off to the next fails them
even when that phase's own unit tests still pass.

Pytest collects the focused ``test_commit_expectation_acceptance_*`` modules
directly; this facade preserves the original module path for callers that
import its public names.
"""

from __future__ import annotations

from tests._commit_expectation_acceptance_helpers import (
    PLAN_REF,
    PROJECT,
    SHA,
    notes_fixture as notes,
)
from tests.test_commit_expectation_acceptance_chains import (
    test_commit_then_completed_verification_monitor_is_met,
    test_opted_out_phases_survive_the_truthy_copy_loop,
    test_phase_worker_chain_ending_at_a_rejected_gate_warns_once,
    test_prepared_completion_commit_settles_met_without_an_advisory,
    test_stopped_monitor_chain_warns_once_across_replays,
)
from tests.test_commit_expectation_acceptance_planners import (
    test_large_phase_opted_out_tale_starts_optional_and_settles_quietly,
    test_large_phase_rejected_plan_gate_is_silent,
    test_large_phase_tale_coder_starts_a_fresh_required_assignment,
    test_large_task_planner_is_unstamped_when_proposing_an_epic,
    test_xlarge_child_epic_planner_and_completed_monitor_are_silent,
)
from tests.test_commit_expectation_acceptance_turns import (
    ALREADY_DONE,
    BLOCKED,
    test_clean_phase_worker_gets_the_ladder_and_settles_with_the_right_loudness,
    test_committing_fallback_coder_sees_no_advisory_and_no_chip,
    test_feature_errors_fall_back_with_a_diagnostic,
    test_in_process_retry_archives_a_stale_reason,
    test_landers_planners_and_researchers_are_never_stamped,
    test_live_advisory_and_settled_record_agree_on_the_evidence,
    test_phase_relaunched_by_bead_id_starts_a_fresh_assignment,
)

__test__ = False

__all__ = [
    "ALREADY_DONE",
    "BLOCKED",
    "PLAN_REF",
    "PROJECT",
    "SHA",
    "notes",
    "test_clean_phase_worker_gets_the_ladder_and_settles_with_the_right_loudness",
    "test_commit_then_completed_verification_monitor_is_met",
    "test_committing_fallback_coder_sees_no_advisory_and_no_chip",
    "test_feature_errors_fall_back_with_a_diagnostic",
    "test_in_process_retry_archives_a_stale_reason",
    "test_landers_planners_and_researchers_are_never_stamped",
    "test_large_phase_opted_out_tale_starts_optional_and_settles_quietly",
    "test_large_phase_rejected_plan_gate_is_silent",
    "test_large_phase_tale_coder_starts_a_fresh_required_assignment",
    "test_large_task_planner_is_unstamped_when_proposing_an_epic",
    "test_live_advisory_and_settled_record_agree_on_the_evidence",
    "test_opted_out_phases_survive_the_truthy_copy_loop",
    "test_phase_relaunched_by_bead_id_starts_a_fresh_assignment",
    "test_phase_worker_chain_ending_at_a_rejected_gate_warns_once",
    "test_prepared_completion_commit_settles_met_without_an_advisory",
    "test_stopped_monitor_chain_warns_once_across_replays",
    "test_xlarge_child_epic_planner_and_completed_monitor_are_silent",
]
