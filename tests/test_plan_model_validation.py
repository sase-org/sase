"""Public host-side plan model validation tests.

Pytest collects the focused ``test_plan_model_validation_*`` modules directly; this
facade preserves the original module path for callers that import the public names.
"""

from __future__ import annotations

from tests.test_plan_model_validation_authoring import (
    INVALID_MODEL_CASES,
    test_archived_committed_plan_validation_skips_live_catalog_model_checks,
    test_validate_and_propose_accept_valid_models_without_advancing_cursor,
    test_validate_and_propose_aggregate_model_and_decision_host_errors,
    test_validate_and_propose_reject_invalid_epic_phase_models,
    test_validate_and_propose_reject_invalid_tale_models,
)
from tests.test_plan_model_validation_direct import (
    test_direct_approval_cross_tier_epic_to_tale_ignores_epic_land_model,
    test_direct_approval_recovery_refuses_invalid_model,
    test_direct_approval_refuses_invalid_model_and_allows_rescues,
)
from tests.test_plan_model_validation_dry_run import (
    test_legacy_epic_to_tale_dry_run_strips_land_model,
    test_live_gate_dry_run_coder_preview_lines,
    test_live_gate_dry_run_matches_preflight_and_handles_cross_tier,
    test_neutral_epic_dry_run_omits_coder,
)
from tests.test_plan_model_validation_execution import (
    test_legacy_execute_refuses_invalid_model_before_writes,
    test_legacy_execute_rescues_invalid_model,
    test_live_gate_preflight_allows_commit_and_valid_overrides,
    test_live_gate_preflight_blocks_invalid_model_before_acceptance,
    test_live_gate_preflight_rejects_worker_sentinel_when_plan_model_invalid,
    test_live_gate_preflight_with_decisions_reads_normalized_option_inputs,
)

__test__ = False

__all__ = [
    "INVALID_MODEL_CASES",
    "test_archived_committed_plan_validation_skips_live_catalog_model_checks",
    "test_direct_approval_cross_tier_epic_to_tale_ignores_epic_land_model",
    "test_direct_approval_recovery_refuses_invalid_model",
    "test_direct_approval_refuses_invalid_model_and_allows_rescues",
    "test_legacy_epic_to_tale_dry_run_strips_land_model",
    "test_legacy_execute_refuses_invalid_model_before_writes",
    "test_legacy_execute_rescues_invalid_model",
    "test_live_gate_dry_run_coder_preview_lines",
    "test_live_gate_dry_run_matches_preflight_and_handles_cross_tier",
    "test_live_gate_preflight_allows_commit_and_valid_overrides",
    "test_live_gate_preflight_blocks_invalid_model_before_acceptance",
    "test_live_gate_preflight_rejects_worker_sentinel_when_plan_model_invalid",
    "test_live_gate_preflight_with_decisions_reads_normalized_option_inputs",
    "test_neutral_epic_dry_run_omits_coder",
    "test_validate_and_propose_accept_valid_models_without_advancing_cursor",
    "test_validate_and_propose_aggregate_model_and_decision_host_errors",
    "test_validate_and_propose_reject_invalid_epic_phase_models",
    "test_validate_and_propose_reject_invalid_tale_models",
]
