"""Tests for read-only evidence resolution."""

from __future__ import annotations

from tests.main._test_artifact_cli_resolve_commits_and_cli import (
    test_resolve_bead_after_slow_commit_is_still_linked,
    test_resolve_budget_exhausted_is_unverified,
    test_resolve_classifies_local_only_text_and_short_sha,
    test_resolve_cli_parser_and_json_dispatch,
    test_resolve_links_remote_commit_and_leaves_unpushed_commit_unverified,
    test_resolve_pushed_commit_with_no_network_call,
    test_resolve_timeout_is_unverified,
)
from tests.main._test_artifact_cli_resolve_cross_project import (
    test_resolve_ignores_cross_project_store_without_hosted_remote,
    test_resolve_marks_ambiguous_cross_project_hits_missing,
    test_resolve_same_repo_two_projects_collapses_to_one,
    test_resolve_two_different_remotes_stays_ambiguous,
    test_resolve_uses_project_prefix_and_links_unique_cross_project_hit,
)
from tests.main._test_artifact_cli_resolve_documents import (
    test_resolve_fetches_each_clone_at_most_once,
    test_resolve_fetches_stale_clone_and_pins_document_to_verified_commit,
    test_resolve_links_document_without_origin_head,
    test_resolve_missing_absent_path_without_origin_head,
    test_resolve_reports_fetch_failure_without_failing_batch,
    test_resolve_unverified_without_usable_origin_branch,
)

__all__ = [
    "test_resolve_bead_after_slow_commit_is_still_linked",
    "test_resolve_budget_exhausted_is_unverified",
    "test_resolve_classifies_local_only_text_and_short_sha",
    "test_resolve_cli_parser_and_json_dispatch",
    "test_resolve_fetches_each_clone_at_most_once",
    "test_resolve_fetches_stale_clone_and_pins_document_to_verified_commit",
    "test_resolve_ignores_cross_project_store_without_hosted_remote",
    "test_resolve_links_document_without_origin_head",
    "test_resolve_links_remote_commit_and_leaves_unpushed_commit_unverified",
    "test_resolve_marks_ambiguous_cross_project_hits_missing",
    "test_resolve_missing_absent_path_without_origin_head",
    "test_resolve_pushed_commit_with_no_network_call",
    "test_resolve_reports_fetch_failure_without_failing_batch",
    "test_resolve_same_repo_two_projects_collapses_to_one",
    "test_resolve_timeout_is_unverified",
    "test_resolve_two_different_remotes_stays_ambiguous",
    "test_resolve_unverified_without_usable_origin_branch",
    "test_resolve_uses_project_prefix_and_links_unique_cross_project_hit",
]
