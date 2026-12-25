"""Grouping-mode refresh paths for finalized Agents-tab display diffs.

Split facade: the tests now live in
``test_agent_display_diff_grouping_clan``,
``test_agent_display_diff_grouping_status``, and
``test_agent_display_diff_grouping_panels``. This module re-exports the
public names so the original import path keeps working. It collects no
tests itself.
"""

from __future__ import annotations

from tests.ace.tui.test_agent_display_diff_grouping_clan import (
    test_layered_clan_status_change_patches_and_dims_finished_wave,
    test_mixed_local_fleet_wave_completion_repaints_label_without_rebuild,
    test_standard_clan_badge_only_change_patches_in_place,
    test_standard_clan_status_bucket_change_rebuilds_instead_of_patching,
)
from tests.ace.tui.test_agent_display_diff_grouping_panels import (
    test_a_bucket_move_beside_a_cosmetic_change_patches_the_sibling_in_place,
    test_a_bucket_move_in_each_of_two_panels_names_both,
    test_a_bucket_move_in_one_panel_leaves_a_sibling_with_no_change_alone,
    test_a_new_status_bucket_in_one_panel_does_not_name_its_siblings,
    test_a_removal_that_drops_a_bucket_rebuilds_only_the_panel_that_lost_it,
    test_a_removal_that_keeps_every_bucket_still_removes_rows_in_place,
    test_a_starting_node_becoming_rendered_is_an_arrival_not_a_bucket_move,
    test_by_status_attribution_is_skipped_for_other_grouping_modes,
    test_folded_mixed_clan_change_repaints_the_banner_under_a_stable_status,
    test_monitoring_row_badge_only_change_stays_on_the_patch_path,
    test_removed_identities_in_a_rebuilt_panel_need_no_in_place_removal,
    test_standard_monitoring_change_repaints_only_its_panels_banner,
)
from tests.ace.tui.test_agent_display_diff_grouping_status import (
    test_by_machine_badge_only_change_patches_in_place,
    test_by_machine_origin_move_refuses_row_patch,
    test_by_machine_status_bucket_move_refuses_row_patch,
    test_by_status_badge_only_change_patches_in_place,
    test_by_status_finalize_bucket_appearance_uses_status_membership_fallback,
    test_by_status_finalize_bucket_move_uses_status_membership_fallback,
    test_by_status_finalize_same_bucket_change_patches_incrementally,
    test_by_status_finalize_subgroup_collapse_uses_status_membership_fallback,
    test_by_status_launch_anchor_change_refuses_row_patch,
    test_by_status_running_to_monitoring_refuses_row_patch,
    test_by_status_status_bucket_move_refuses_row_patch,
    test_stale_widget_grouping_mode_falls_back_to_full_rebuild,
)

__test__ = False

__all__ = [
    "test_a_bucket_move_beside_a_cosmetic_change_patches_the_sibling_in_place",
    "test_a_bucket_move_in_each_of_two_panels_names_both",
    "test_a_bucket_move_in_one_panel_leaves_a_sibling_with_no_change_alone",
    "test_a_new_status_bucket_in_one_panel_does_not_name_its_siblings",
    "test_a_removal_that_drops_a_bucket_rebuilds_only_the_panel_that_lost_it",
    "test_a_removal_that_keeps_every_bucket_still_removes_rows_in_place",
    "test_a_starting_node_becoming_rendered_is_an_arrival_not_a_bucket_move",
    "test_by_machine_badge_only_change_patches_in_place",
    "test_by_machine_origin_move_refuses_row_patch",
    "test_by_machine_status_bucket_move_refuses_row_patch",
    "test_by_status_attribution_is_skipped_for_other_grouping_modes",
    "test_by_status_badge_only_change_patches_in_place",
    "test_by_status_finalize_bucket_appearance_uses_status_membership_fallback",
    "test_by_status_finalize_bucket_move_uses_status_membership_fallback",
    "test_by_status_finalize_same_bucket_change_patches_incrementally",
    "test_by_status_finalize_subgroup_collapse_uses_status_membership_fallback",
    "test_by_status_launch_anchor_change_refuses_row_patch",
    "test_by_status_running_to_monitoring_refuses_row_patch",
    "test_by_status_status_bucket_move_refuses_row_patch",
    "test_folded_mixed_clan_change_repaints_the_banner_under_a_stable_status",
    "test_layered_clan_status_change_patches_and_dims_finished_wave",
    "test_mixed_local_fleet_wave_completion_repaints_label_without_rebuild",
    "test_monitoring_row_badge_only_change_stays_on_the_patch_path",
    "test_removed_identities_in_a_rebuilt_panel_need_no_in_place_removal",
    "test_stale_widget_grouping_mode_falls_back_to_full_rebuild",
    "test_standard_clan_badge_only_change_patches_in_place",
    "test_standard_clan_status_bucket_change_rebuilds_instead_of_patching",
    "test_standard_monitoring_change_repaints_only_its_panels_banner",
]
