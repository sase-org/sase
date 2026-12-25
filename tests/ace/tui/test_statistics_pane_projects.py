"""Projects-report integration coverage for the Statistics pane.

Split facade: the tests now live in
``test_statistics_pane_projects_grouping``,
``test_statistics_pane_projects_workers``, and
``test_statistics_pane_projects_revalidation``. This module re-exports the
public test names so the original import path keeps working. It collects no
tests itself.
"""

from __future__ import annotations

from tests.ace.tui.test_statistics_pane_projects_grouping import (
    test_compact_and_stacked_projects_renders_match_shared_compose,
    test_language_grouping_while_pending_shows_measuring_without_reload,
    test_merge_keeps_output_and_matches_projects_by_key,
    test_merged_code_report_produces_language_rows,
    test_one_project_scope_defaults_to_model_and_skips_project_when_cycling,
    test_projects_pane_renders_by_language_with_repo_names,
    test_several_projects_cycle_every_grouping_without_loading,
    test_zero_run_project_is_not_an_empty_state,
)
from tests.ace.tui.test_statistics_pane_projects_revalidation import (
    test_blocked_projects_range_change_does_not_paint_stale_body,
    test_failed_refresh_after_bounds_moved_keeps_report,
    test_projects_revalidation_tick_never_paints_loading_or_codeless,
    test_selection_identity_excludes_resolved_bounds,
    test_user_range_change_still_paints_loading,
)
from tests.ace.tui.test_statistics_pane_projects_workers import (
    test_code_failure_keeps_output_and_ends_measuring,
    test_failed_refresh_retains_the_last_good_projects_report,
    test_late_code_result_from_an_old_generation_is_ignored,
    test_load_project_code_stats_is_the_visual_seam,
    test_projects_paints_output_while_code_worker_is_blocked,
    test_refs_conflict_keeps_painted_until_fresh_code,
)

__test__ = False

__all__ = [
    "test_blocked_projects_range_change_does_not_paint_stale_body",
    "test_code_failure_keeps_output_and_ends_measuring",
    "test_compact_and_stacked_projects_renders_match_shared_compose",
    "test_failed_refresh_after_bounds_moved_keeps_report",
    "test_failed_refresh_retains_the_last_good_projects_report",
    "test_language_grouping_while_pending_shows_measuring_without_reload",
    "test_late_code_result_from_an_old_generation_is_ignored",
    "test_load_project_code_stats_is_the_visual_seam",
    "test_merge_keeps_output_and_matches_projects_by_key",
    "test_merged_code_report_produces_language_rows",
    "test_one_project_scope_defaults_to_model_and_skips_project_when_cycling",
    "test_projects_paints_output_while_code_worker_is_blocked",
    "test_projects_pane_renders_by_language_with_repo_names",
    "test_projects_revalidation_tick_never_paints_loading_or_codeless",
    "test_refs_conflict_keeps_painted_until_fresh_code",
    "test_selection_identity_excludes_resolved_bounds",
    "test_several_projects_cycle_every_grouping_without_loading",
    "test_user_range_change_still_paints_loading",
    "test_zero_run_project_is_not_an_empty_state",
]
