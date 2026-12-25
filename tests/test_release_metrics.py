"""Release metric calculations use fixture histories with known answers.

This module is a facade preserving the original import path. The tests now
live in :mod:`tests.test_release_metrics_green`,
:mod:`tests.test_release_metrics_figures`,
:mod:`tests.test_release_metrics_core_lag`,
:mod:`tests.test_release_metrics_history`, and
:mod:`tests.test_release_metrics_inventory`; shared builders live in
:mod:`tests._release_metrics_helpers`. Only public names are re-exported
here, never ``_``-private helpers.

The metrics fixture loads ``tools/_release_metrics.py``.
"""

from __future__ import annotations

from tests._release_metrics_helpers import ROOT, SCRIPT, TOOLS_DIR
from tests._release_metrics_helpers import metrics_fixture as metrics
from tests.test_release_metrics_core_lag import (
    test_core_lag_counts_unreadable_pins_and_reports_them,
    test_core_lag_sums_uncontained_pin_time_and_uses_complete_release_boundary,
    test_core_lag_treats_legacy_tags_without_completeness_contract_as_unknown,
)
from tests.test_release_metrics_figures import (
    test_all_figures_have_known_fixture_values_and_explicit_denominators,
    test_empty_samples_render_as_na_instead_of_zero_percent,
)
from tests.test_release_metrics_green import (
    test_partial_full_ci_evidence_never_reads_as_release_green,
    test_release_green_requires_exact_sha_and_every_n1_blocker,
    test_scheduled_and_dispatched_full_ci_count_equally,
)
from tests.test_release_metrics_history import (
    test_commit_range_reader_subtracts_base_reachability_without_compare_cap,
    test_job_reads_retry_transient_github_server_errors,
    test_metrics_tool_paths_are_present,
    test_pypi_history_requires_timestamps_digests_and_yank_state,
    test_tag_history_includes_commit_timestamp_for_burned_version_metric,
)
from tests.test_release_metrics_inventory import (
    test_metrics_inventory_projection_matches_valid_bytes,
    test_metrics_inventory_rejects_conflicting_workflow_job_mapping,
    test_metrics_inventory_rejects_duplicate_check_id,
    test_metrics_inventory_rejects_duplicate_json_keys,
    test_metrics_inventory_rejects_unmapped_blocking_evidence,
)

# The re-exported tests must not be collected twice: pytest collects
# this module (zero tests) and each home module (the real tests).
__test__ = False

__all__ = [
    "ROOT",
    "SCRIPT",
    "TOOLS_DIR",
    "metrics",
    "test_all_figures_have_known_fixture_values_and_explicit_denominators",
    "test_commit_range_reader_subtracts_base_reachability_without_compare_cap",
    "test_core_lag_counts_unreadable_pins_and_reports_them",
    "test_core_lag_sums_uncontained_pin_time_and_uses_complete_release_boundary",
    "test_core_lag_treats_legacy_tags_without_completeness_contract_as_unknown",
    "test_empty_samples_render_as_na_instead_of_zero_percent",
    "test_job_reads_retry_transient_github_server_errors",
    "test_metrics_inventory_projection_matches_valid_bytes",
    "test_metrics_inventory_rejects_conflicting_workflow_job_mapping",
    "test_metrics_inventory_rejects_duplicate_check_id",
    "test_metrics_inventory_rejects_duplicate_json_keys",
    "test_metrics_inventory_rejects_unmapped_blocking_evidence",
    "test_metrics_tool_paths_are_present",
    "test_partial_full_ci_evidence_never_reads_as_release_green",
    "test_pypi_history_requires_timestamps_digests_and_yank_state",
    "test_release_green_requires_exact_sha_and_every_n1_blocker",
    "test_scheduled_and_dispatched_full_ci_count_equally",
    "test_tag_history_includes_commit_timestamp_for_burned_version_metric",
]
