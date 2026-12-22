"""Facade and core CLI coverage for strict plan validation.

Pytest collects the focused ``test_plan_validate_*`` modules directly; this facade
preserves the original module path for callers that import the public names.
"""

from __future__ import annotations

from tests._plan_validate_helpers import (
    MALFORMED_HEADER_EPIC,
    VALID_EPIC,
    VALID_TALE,
)
from tests.test_plan_validate_cli import (
    test_cli_rejects_malformed_header_block_with_location_bearing_diagnostic,
    test_epic_failure_renders_size_parent_schema_and_minimal_example,
    test_explain_precedes_human_results_for_both_tiers_on_success_and_failure,
    test_explain_precedes_human_results_for_legend_and_json_explain,
    test_explain_teaches_legend_tier,
    test_explain_teaches_tale_model_routing,
    test_explain_teaches_the_commit_opt_out_for_both_tiers,
    test_failure_human_output_is_location_bearing_and_self_teaching,
    test_failure_json_envelope_has_core_parity,
    test_json_explain_adds_explanation_without_changing_base_envelope,
    test_parser_accepts_all_validate_options,
    test_parser_auto_detects_tier_and_rejects_removed_tier,
    test_plan_command_dispatches_validate,
    test_plan_validate_rejects_legacy_sizeless_tale_in_authoring_mode,
    test_valid_epic_and_json_quiet_mode,
    test_valid_human_output_and_quiet_mode,
    test_validate_help_describes_authored_tier_and_sorted_options,
)
from tests.test_plan_validate_epic import (
    test_facade_accepts_explicit_models_for_every_phase_size,
    test_facade_rehydrates_normalized_epic_phases,
    test_facade_rehydrates_the_phase_and_tale_commit_opt_out,
    test_facade_reports_header_invalid_as_error,
    test_facade_surfaces_proposed_by,
    test_facade_warns_when_planning_phase_sets_expect_commit,
    test_file_facade_supports_authoring_and_legacy_launch_modes,
)
from tests.test_plan_validate_legend import (
    test_facade_errors_when_legend_has_too_few_xlarge_phases,
    test_facade_rehydrates_legend_list_research,
    test_facade_rehydrates_valid_legend_research_and_mixed_phases,
    test_facade_rejects_legend_url_research,
    test_facade_requires_legend_phase_descriptions,
)
from tests.test_plan_validate_tale import (
    test_facade_accepts_canonical_direct_tale_sizes,
    test_facade_rehydrates_all_diagnostics_and_is_frozen,
    test_facade_rehydrates_proposed_model_attribution,
    test_facade_rehydrates_valid_tale_and_ordered_schema,
    test_facade_rejects_over_sized_tales_in_authoring_mode,
    test_facade_rejects_unknown_wire_schema_version,
    test_facade_surfaces_machine_local_project,
    test_legacy_over_sized_tale_is_normalized_for_launch,
    test_legacy_parent_is_accepted_with_migration_warning,
    test_tale_size_is_required_for_authoring_and_legacy_safe_for_launch,
)

__test__ = False

__all__ = [
    "MALFORMED_HEADER_EPIC",
    "VALID_EPIC",
    "VALID_TALE",
    "test_cli_rejects_malformed_header_block_with_location_bearing_diagnostic",
    "test_epic_failure_renders_size_parent_schema_and_minimal_example",
    "test_explain_precedes_human_results_for_both_tiers_on_success_and_failure",
    "test_explain_precedes_human_results_for_legend_and_json_explain",
    "test_explain_teaches_legend_tier",
    "test_explain_teaches_tale_model_routing",
    "test_explain_teaches_the_commit_opt_out_for_both_tiers",
    "test_facade_accepts_canonical_direct_tale_sizes",
    "test_facade_accepts_explicit_models_for_every_phase_size",
    "test_facade_errors_when_legend_has_too_few_xlarge_phases",
    "test_facade_rehydrates_all_diagnostics_and_is_frozen",
    "test_facade_rehydrates_legend_list_research",
    "test_facade_rehydrates_normalized_epic_phases",
    "test_facade_rehydrates_proposed_model_attribution",
    "test_facade_rehydrates_the_phase_and_tale_commit_opt_out",
    "test_facade_rehydrates_valid_legend_research_and_mixed_phases",
    "test_facade_rehydrates_valid_tale_and_ordered_schema",
    "test_facade_rejects_legend_url_research",
    "test_facade_rejects_over_sized_tales_in_authoring_mode",
    "test_facade_rejects_unknown_wire_schema_version",
    "test_facade_reports_header_invalid_as_error",
    "test_facade_requires_legend_phase_descriptions",
    "test_facade_surfaces_machine_local_project",
    "test_facade_surfaces_proposed_by",
    "test_facade_warns_when_planning_phase_sets_expect_commit",
    "test_failure_human_output_is_location_bearing_and_self_teaching",
    "test_failure_json_envelope_has_core_parity",
    "test_file_facade_supports_authoring_and_legacy_launch_modes",
    "test_json_explain_adds_explanation_without_changing_base_envelope",
    "test_legacy_over_sized_tale_is_normalized_for_launch",
    "test_legacy_parent_is_accepted_with_migration_warning",
    "test_parser_accepts_all_validate_options",
    "test_parser_auto_detects_tier_and_rejects_removed_tier",
    "test_plan_command_dispatches_validate",
    "test_plan_validate_rejects_legacy_sizeless_tale_in_authoring_mode",
    "test_tale_size_is_required_for_authoring_and_legacy_safe_for_launch",
    "test_valid_epic_and_json_quiet_mode",
    "test_valid_human_output_and_quiet_mode",
    "test_validate_help_describes_authored_tier_and_sorted_options",
]
