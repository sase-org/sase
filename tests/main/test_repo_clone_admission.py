"""Exercise repo open resolution, preflight and staging with local fixtures."""

from __future__ import annotations

from tests.main._repo_clone_admission_helpers import host_fixture as host
from tests.main._test_repo_clone_admission_external import (
    test_admitted_external_clone_and_dirty_reuse_below_floor,
    test_external_refusal_precedes_host_and_provider_io,
    test_external_requires_contained_matching_root,
    test_malformed_floor_is_a_cli_error,
    test_provider_wait_rechecks_before_clone,
)
from tests.main._test_repo_clone_admission_linked import (
    test_github_redirect_checks_configured_linked_target,
    test_linked_clone_is_private_until_ready,
    test_linked_gc_is_disabled_before_fetch_only_for_on_demand_clones,
    test_linked_local_clone_rechecks_after_host_preparation,
    test_wrong_linked_origin_does_not_bypass_floor,
)
from tests.main._test_repo_clone_admission_sidecars import (
    test_dirty_matching_research_reuse_needs_no_seed_or_probe,
    test_legacy_ensure_refuses_before_sidecar_io,
    test_reference_fallback_rechecks_space_and_preserves_old_checkout,
    test_remote_cutover_refusal_preserves_existing_checkout,
    test_research_checks_workspace_seed_and_stage_before_bootstrap,
    test_research_refuses_redirected_inventory_path,
)

__all__ = [
    "host",
    "test_admitted_external_clone_and_dirty_reuse_below_floor",
    "test_dirty_matching_research_reuse_needs_no_seed_or_probe",
    "test_external_refusal_precedes_host_and_provider_io",
    "test_external_requires_contained_matching_root",
    "test_github_redirect_checks_configured_linked_target",
    "test_legacy_ensure_refuses_before_sidecar_io",
    "test_linked_clone_is_private_until_ready",
    "test_linked_gc_is_disabled_before_fetch_only_for_on_demand_clones",
    "test_linked_local_clone_rechecks_after_host_preparation",
    "test_malformed_floor_is_a_cli_error",
    "test_provider_wait_rechecks_before_clone",
    "test_reference_fallback_rechecks_space_and_preserves_old_checkout",
    "test_remote_cutover_refusal_preserves_existing_checkout",
    "test_research_checks_workspace_seed_and_stage_before_bootstrap",
    "test_research_refuses_redirected_inventory_path",
    "test_wrong_linked_origin_does_not_bypass_floor",
]
