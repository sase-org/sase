"""Public import facade for inventory-scope tests.

Pytest collects the focused modules directly; this facade preserves the original
module path for callers that import the public test functions.
"""

from __future__ import annotations

from tests.agents_sync.test_inventory_scope_git_lookups import (
    test_commit_record_reuses_known_and_cached_lookups,
    test_history_sha_is_reused_without_per_marker_git,
    test_repeated_marker_shas_and_root_aliases_share_one_lookup,
    test_unrelated_population_does_not_increase_expensive_git_lookups,
)
from tests.agents_sync.test_inventory_scope_prefilter import (
    test_artifact_index_query_pushes_requested_hood_candidates_before_hydration,
    test_dismissed_records_pushes_research_prefixes_before_hydration,
    test_dismissed_summaries_are_filtered_before_json_hydration,
    test_indexed_and_dismissed_scope_helpers_cover_fallbacks_and_reuse,
)
from tests.agents_sync.test_inventory_scope_publication import (
    test_commit_drain_passes_selected_hoods_to_inventory,
    test_publish_agent_hood_builds_inventory_for_that_hood_only,
)
from tests.agents_sync.test_inventory_scope_selection import (
    test_empty_requested_hoods_returns_no_work_without_git,
    test_research_swarm_scoped_inventory_parity_prefixes_and_hydration,
    test_scoped_inventory_matches_full_selected_hood_and_skips_unrelated_payloads,
)

__test__ = False

__all__ = [
    "test_artifact_index_query_pushes_requested_hood_candidates_before_hydration",
    "test_commit_drain_passes_selected_hoods_to_inventory",
    "test_commit_record_reuses_known_and_cached_lookups",
    "test_dismissed_records_pushes_research_prefixes_before_hydration",
    "test_dismissed_summaries_are_filtered_before_json_hydration",
    "test_empty_requested_hoods_returns_no_work_without_git",
    "test_history_sha_is_reused_without_per_marker_git",
    "test_indexed_and_dismissed_scope_helpers_cover_fallbacks_and_reuse",
    "test_publish_agent_hood_builds_inventory_for_that_hood_only",
    "test_repeated_marker_shas_and_root_aliases_share_one_lookup",
    "test_research_swarm_scoped_inventory_parity_prefixes_and_hydration",
    "test_scoped_inventory_matches_full_selected_hood_and_skips_unrelated_payloads",
    "test_unrelated_population_does_not_increase_expensive_git_lookups",
]
