"""Public shared plan-display loading and rendering tests.

Pytest collects the focused ``test_plan_display_*`` modules directly; this facade
preserves the original module path for callers that import the public test functions.
"""

from __future__ import annotations

from tests.test_plan_display_bead_page import (
    test_bead_page_line_reflows_without_inserting_url_whitespace,
    test_bead_page_url_text_handles_url_shapes,
    test_render_plan_document_omits_page_row_by_default,
    test_render_plan_document_places_page_after_bead_row,
    test_render_plan_document_places_page_after_final_non_bead_provenance,
)
from tests.test_plan_display_counts import (
    test_plan_field_rows_keep_path_last_regardless_of_include_counts,
    test_plan_field_rows_keep_phase_count_and_flag_waves_unavailable_for_a_cycle,
    test_plan_field_rows_omit_counts_by_default,
    test_plan_field_rows_omit_counts_for_a_tale_even_when_opted_in,
    test_plan_field_rows_place_counts_between_goal_and_path_when_opted_in,
    test_plan_field_rows_pluralize_counts_for_multiple_phases_and_one_wave,
    test_plan_field_rows_report_unavailable_counts_when_phase_data_is_unavailable,
)
from tests.test_plan_display_legend import (
    test_legend_xlarge_phases_use_star_glyph_and_support_uses_diamond,
    test_plan_field_rows_render_research_after_goal,
    test_plan_field_rows_summarize_additional_research_locators,
    test_shared_loader_rehydrates_legend_research_and_phases,
)
from tests.test_plan_display_provenance import (
    test_malformed_header_block_leaves_authored_metadata_visible,
    test_parent_provenance_normalization_is_idempotent_and_display_only,
    test_provenance_row_summarizes_entries_beyond_the_display_limit,
    test_provenance_rows_are_absent_without_a_header_block,
    test_provenance_rows_follow_fields_and_match_tui_section,
)
from tests.test_plan_display_rendering import (
    test_plan_logical_text_appends_trailing_newline_after_decisions,
    test_shared_loader_converts_epic_phases_and_renderer_matches_tui_logical_text,
    test_shared_loader_normalizes_valid_tale_and_reports_missing,
    test_shared_renderer_folds_overlong_basename_without_loss,
    test_shared_renderer_starts_fitting_basename_on_continuation_line,
)
from tests.test_plan_display_size import (
    test_plan_field_rows_append_tale_model_to_size_chip,
    test_plan_field_rows_omit_plan_level_size_for_epics,
    test_plan_field_rows_render_authored_tale_size_chip,
    test_plan_field_rows_render_epic_land_model,
    test_plan_field_rows_render_invalid_tale_size_as_unavailable,
    test_plan_field_rows_render_legacy_over_sized_tale_as_defaulted,
    test_plan_field_rows_render_legacy_tale_size_as_defaulted,
    test_unavailable_plan_metadata_has_no_plan_level_size,
)

__test__ = False

__all__ = [
    "test_bead_page_line_reflows_without_inserting_url_whitespace",
    "test_bead_page_url_text_handles_url_shapes",
    "test_legend_xlarge_phases_use_star_glyph_and_support_uses_diamond",
    "test_malformed_header_block_leaves_authored_metadata_visible",
    "test_parent_provenance_normalization_is_idempotent_and_display_only",
    "test_plan_field_rows_append_tale_model_to_size_chip",
    "test_plan_field_rows_keep_path_last_regardless_of_include_counts",
    "test_plan_field_rows_keep_phase_count_and_flag_waves_unavailable_for_a_cycle",
    "test_plan_field_rows_omit_counts_by_default",
    "test_plan_field_rows_omit_counts_for_a_tale_even_when_opted_in",
    "test_plan_field_rows_omit_plan_level_size_for_epics",
    "test_plan_field_rows_place_counts_between_goal_and_path_when_opted_in",
    "test_plan_field_rows_pluralize_counts_for_multiple_phases_and_one_wave",
    "test_plan_field_rows_render_authored_tale_size_chip",
    "test_plan_field_rows_render_epic_land_model",
    "test_plan_field_rows_render_invalid_tale_size_as_unavailable",
    "test_plan_field_rows_render_legacy_over_sized_tale_as_defaulted",
    "test_plan_field_rows_render_legacy_tale_size_as_defaulted",
    "test_plan_field_rows_render_research_after_goal",
    "test_plan_field_rows_report_unavailable_counts_when_phase_data_is_unavailable",
    "test_plan_field_rows_summarize_additional_research_locators",
    "test_plan_logical_text_appends_trailing_newline_after_decisions",
    "test_provenance_row_summarizes_entries_beyond_the_display_limit",
    "test_provenance_rows_are_absent_without_a_header_block",
    "test_provenance_rows_follow_fields_and_match_tui_section",
    "test_render_plan_document_omits_page_row_by_default",
    "test_render_plan_document_places_page_after_bead_row",
    "test_render_plan_document_places_page_after_final_non_bead_provenance",
    "test_shared_loader_converts_epic_phases_and_renderer_matches_tui_logical_text",
    "test_shared_loader_normalizes_valid_tale_and_reports_missing",
    "test_shared_loader_rehydrates_legend_research_and_phases",
    "test_shared_renderer_folds_overlong_basename_without_loss",
    "test_shared_renderer_starts_fitting_basename_on_continuation_line",
    "test_unavailable_plan_metadata_has_no_plan_level_size",
]
