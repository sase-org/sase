"""Publication-hood routing and legacy research-root migration tests.

Pytest collects the focused ``test_publication_hoods_*`` modules directly; this
facade preserves the original module path for callers that import its public names.
"""

from __future__ import annotations

from tests.agents_sync._publication_hoods_helpers import OWNER, PROJECT
from tests.agents_sync.test_publication_hoods_legacy_split import (
    test_legacy_research_snapshot_splits_and_merges_existing_shards,
    test_legacy_split_rejects_existing_destination_containing_misrouted_run,
)
from tests.agents_sync.test_publication_hoods_migration_cache import (
    test_failed_split_apply_replans_from_disk_without_stale_root_cache,
    test_warm_research_cache_is_evicted_when_split_is_planned,
)
from tests.agents_sync.test_publication_hoods_migration_planning import (
    test_omitted_split_destination_is_refused_with_repair_hint,
    test_research_migration_rejects_ownership_collision_with_retained_history,
    test_research_root_omitted_from_valid_manifest_is_refused_before_publish,
    test_selected_bare_research_run_survives_root_migration,
    test_targeted_research_plan_migrates_root_and_keeps_unselected_shard,
    test_unrelated_omitted_snapshot_remains_diagnostic_only,
)
from tests.agents_sync.test_publication_hoods_migration_transaction import (
    test_targeted_migration_apply_limit_is_repository_scoped,
    test_two_research_swarms_in_one_prepare_split_publish_and_record_digests,
)
from tests.agents_sync.test_publication_hoods_routing import (
    test_in_publication_hood_covers_prefixes_sessions_fallback_and_similar_names,
    test_reconcile_includes_requested_linked_hoods_with_local_runs,
    test_research_publication_hoods_are_disjoint_by_swarm,
)

__test__ = False

__all__ = [
    "OWNER",
    "PROJECT",
    "test_failed_split_apply_replans_from_disk_without_stale_root_cache",
    "test_in_publication_hood_covers_prefixes_sessions_fallback_and_similar_names",
    "test_legacy_research_snapshot_splits_and_merges_existing_shards",
    "test_legacy_split_rejects_existing_destination_containing_misrouted_run",
    "test_omitted_split_destination_is_refused_with_repair_hint",
    "test_reconcile_includes_requested_linked_hoods_with_local_runs",
    "test_research_migration_rejects_ownership_collision_with_retained_history",
    "test_research_publication_hoods_are_disjoint_by_swarm",
    "test_research_root_omitted_from_valid_manifest_is_refused_before_publish",
    "test_selected_bare_research_run_survives_root_migration",
    "test_targeted_migration_apply_limit_is_repository_scoped",
    "test_targeted_research_plan_migrates_root_and_keeps_unselected_shard",
    "test_two_research_swarms_in_one_prepare_split_publish_and_record_digests",
    "test_unrelated_omitted_snapshot_remains_diagnostic_only",
    "test_warm_research_cache_is_evicted_when_split_is_planned",
]
