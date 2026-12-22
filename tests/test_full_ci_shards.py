"""Tests for ``tools/full_ci_shards``, Full CI's shard handoff.

Pytest collects the focused ``test_full_ci_shards_*`` modules directly; this facade
preserves the original module path for callers that import the public names.
"""

from __future__ import annotations

from tests._full_ci_shards_helpers import (
    CORE,
    FAILED,
    ROOT,
    RUN_ID,
    SHA,
    ShardSet,
    repo_fixture as repo,
    shards_fixture as shards,
    tool_fixture as tool,
    writer_fixture as writer,
)
from tests.test_full_ci_shards_coverage import (
    cold_repo,
    covered_repo,
    test_a_union_below_the_threshold_fails_like_an_unsharded_run,
    test_complementary_shards_pass_the_threshold_only_together,
    test_coverage_of_another_source_tree_is_refused,
    test_one_unusable_database_fails_the_leg_without_a_partial_report,
    test_shard_coverage_ignores_temporary_sase_packages,
)
from tests.test_full_ci_shards_sessions import (
    test_a_passing_shard_never_hides_a_broken_one,
    test_an_untrustworthy_session_is_invalid_evidence,
    test_green_shards_become_one_green_session,
    test_one_failing_shard_is_a_valid_red_session,
)
from tests.test_full_ci_shards_set import (
    test_a_new_test_file_belongs_to_exactly_one_shard,
    test_a_partial_rerun_asks_for_a_fresh_run,
    test_anything_but_the_planned_shard_set_fails_closed,
    test_stage_needs_nothing_but_the_standard_library,
    test_stage_reports_missing_inputs_but_still_stages_the_rest,
)
from tests.test_full_ci_shards_timings import (
    test_a_bad_recording_publishes_nothing_but_stays_green,
    test_a_red_but_finished_suite_still_publishes_timings,
    test_an_interrupted_shard_never_publishes_a_partial_table,
    test_timings_are_published_only_when_asked_for,
    test_timings_from_two_runners_fold_once_into_the_whole_suite_table,
    timed,
)

__test__ = False

__all__ = [
    "CORE",
    "FAILED",
    "ROOT",
    "RUN_ID",
    "SHA",
    "ShardSet",
    "cold_repo",
    "covered_repo",
    "repo",
    "shards",
    "test_a_bad_recording_publishes_nothing_but_stays_green",
    "test_a_new_test_file_belongs_to_exactly_one_shard",
    "test_a_partial_rerun_asks_for_a_fresh_run",
    "test_a_passing_shard_never_hides_a_broken_one",
    "test_a_red_but_finished_suite_still_publishes_timings",
    "test_a_union_below_the_threshold_fails_like_an_unsharded_run",
    "test_an_interrupted_shard_never_publishes_a_partial_table",
    "test_an_untrustworthy_session_is_invalid_evidence",
    "test_anything_but_the_planned_shard_set_fails_closed",
    "test_complementary_shards_pass_the_threshold_only_together",
    "test_coverage_of_another_source_tree_is_refused",
    "test_green_shards_become_one_green_session",
    "test_one_failing_shard_is_a_valid_red_session",
    "test_one_unusable_database_fails_the_leg_without_a_partial_report",
    "test_shard_coverage_ignores_temporary_sase_packages",
    "test_stage_needs_nothing_but_the_standard_library",
    "test_stage_reports_missing_inputs_but_still_stages_the_rest",
    "test_timings_are_published_only_when_asked_for",
    "test_timings_from_two_runners_fold_once_into_the_whole_suite_table",
    "timed",
    "tool",
    "writer",
]
