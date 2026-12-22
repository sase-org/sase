"""Public retry-retired outbox tests.

Pytest collects the focused ``test_retry_retired_*`` modules directly; this facade
preserves the original module path for callers that import the public test functions.
"""

from __future__ import annotations

from tests.agents_sync.test_git_sync_outbox.test_retry_retired_acknowledgement import (
    test_retry_retired_acknowledges_a_session_page_not_an_unrelated_readme,
    test_retry_retired_does_not_ack_a_page_without_the_requested_revision,
    test_retry_retired_does_not_clear_referenced_by_terminal_rows,
    test_retry_retired_handles_multiple_primary_revisions,
    test_retry_retired_leaves_failed_push_retryable_and_isolates_projects,
    test_retry_retired_revives_and_acknowledges_a_legacy_mismatch,
)
from tests.agents_sync.test_git_sync_outbox.test_retry_retired_e2e_recovery import (
    test_retry_retired_e2e_legacy_research_row_recovers_linked_and_skips_unrequested_sibling,
    test_retry_retired_e2e_publishes_to_a_local_bare_remote,
    test_retry_retired_e2e_recovers_linked_session_and_quarantined_flag,
)
from tests.agents_sync.test_git_sync_outbox.test_retry_retired_e2e_retention import (
    test_retry_retired_e2e_bounded_retry_limit_keeps_unselected_rows_intact,
    test_retry_retired_e2e_concurrent_enqueue_and_push_rejection_recomputes_with_stable_requests,
    test_retry_retired_e2e_failed_push_and_missing_revision_sha_keep_outbox_rows,
    test_retry_retired_e2e_keeps_missing_source_and_grace_aged_unresolved_prompt,
    test_retry_retired_e2e_parks_withheld_content_without_attempt_charges,
)

__test__ = False

__all__ = [
    "test_retry_retired_acknowledges_a_session_page_not_an_unrelated_readme",
    "test_retry_retired_does_not_ack_a_page_without_the_requested_revision",
    "test_retry_retired_does_not_clear_referenced_by_terminal_rows",
    "test_retry_retired_e2e_bounded_retry_limit_keeps_unselected_rows_intact",
    "test_retry_retired_e2e_concurrent_enqueue_and_push_rejection_recomputes_with_stable_requests",
    "test_retry_retired_e2e_failed_push_and_missing_revision_sha_keep_outbox_rows",
    "test_retry_retired_e2e_keeps_missing_source_and_grace_aged_unresolved_prompt",
    "test_retry_retired_e2e_legacy_research_row_recovers_linked_and_skips_unrequested_sibling",
    "test_retry_retired_e2e_parks_withheld_content_without_attempt_charges",
    "test_retry_retired_e2e_publishes_to_a_local_bare_remote",
    "test_retry_retired_e2e_recovers_linked_session_and_quarantined_flag",
    "test_retry_retired_handles_multiple_primary_revisions",
    "test_retry_retired_leaves_failed_push_retryable_and_isolates_projects",
    "test_retry_retired_revives_and_acknowledges_a_legacy_mismatch",
]
