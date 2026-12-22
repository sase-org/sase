"""Snapshot read-cap and pre-write byte-guard tests.

Pytest collects the focused ``test_snapshot_size_guards_*`` modules directly; this
facade preserves the original module path for callers that import its public names.
"""

from __future__ import annotations

from tests.agents_sync._snapshot_size_guard_helpers import OWNER, PROJECT
from tests.agents_sync.test_snapshot_size_guards_cache import (
    test_changed_snapshot_and_changed_digest_never_serve_stale_cache,
    test_over_16mib_rejected_on_warm_summary_and_base_cache_hits,
)
from tests.agents_sync.test_snapshot_size_guards_migration import (
    OTHER_OWNER,
    test_full_sync_migrates_padded_owners_in_either_order_without_local_runs,
    test_unrelated_publish_leaves_padded_root_and_targeted_fresh_selection_migrates,
)
from tests.agents_sync.test_snapshot_size_guards_read_cap import (
    test_bounded_reader_reads_cap_plus_one_propagates_timeout_and_keeps_run_files_unbounded,
    test_repair_owner_manifest_propagates_timeout,
    test_snapshot_read_exact_16mib_boundary_and_padded_past_4mib,
)
from tests.agents_sync.test_snapshot_size_guards_write_guard import (
    test_limits_unchanged_and_write_guard_exact_boundary,
    test_planners_digest_repair_and_state_repair_enforce_4mib_write_guard,
)

__test__ = False

__all__ = [
    "OTHER_OWNER",
    "OWNER",
    "PROJECT",
    "test_bounded_reader_reads_cap_plus_one_propagates_timeout_and_keeps_run_files_unbounded",
    "test_changed_snapshot_and_changed_digest_never_serve_stale_cache",
    "test_full_sync_migrates_padded_owners_in_either_order_without_local_runs",
    "test_limits_unchanged_and_write_guard_exact_boundary",
    "test_over_16mib_rejected_on_warm_summary_and_base_cache_hits",
    "test_planners_digest_repair_and_state_repair_enforce_4mib_write_guard",
    "test_repair_owner_manifest_propagates_timeout",
    "test_snapshot_read_exact_16mib_boundary_and_padded_past_4mib",
    "test_unrelated_publish_leaves_padded_root_and_targeted_fresh_selection_migrates",
]
