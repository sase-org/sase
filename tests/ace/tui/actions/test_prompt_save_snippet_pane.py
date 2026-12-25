"""Snippet-pane workflows for prompt-bar saves.

Split into focused modules; this module re-exports every test so the
original import path keeps working.
"""

from __future__ import annotations

from .test_prompt_save_snippet_pane_conflicts import (
    test_dirty_snippet_cancel_confirms_and_restores_origin_cursor,
    test_launch_with_dirty_snippet_confirms_and_excludes_snippet_payload,
    test_refresh_snippet_save_warning_recomputes_from_catalog,
    test_snippet_pane_apply_failed_offers_retry,
    test_snippet_pane_conflict_reload_refreshes_digest_then_saves,
    test_snippet_pane_conflict_retains_draft,
)
from .test_prompt_save_snippet_pane_saves import (
    test_gt_new_snippet_loop_writes_publishes_expands_and_restores_cursor,
    test_snippet_pane_changed_on_disk_reload_updates_draft,
    test_snippet_pane_confirmation_save_writes_publishes_and_closes,
    test_snippet_pane_failed_write_keeps_draft,
    test_snippet_pane_no_change_closes_without_write,
)

__test__ = False

__all__ = [
    "test_dirty_snippet_cancel_confirms_and_restores_origin_cursor",
    "test_gt_new_snippet_loop_writes_publishes_expands_and_restores_cursor",
    "test_launch_with_dirty_snippet_confirms_and_excludes_snippet_payload",
    "test_refresh_snippet_save_warning_recomputes_from_catalog",
    "test_snippet_pane_apply_failed_offers_retry",
    "test_snippet_pane_changed_on_disk_reload_updates_draft",
    "test_snippet_pane_confirmation_save_writes_publishes_and_closes",
    "test_snippet_pane_conflict_reload_refreshes_digest_then_saves",
    "test_snippet_pane_conflict_retains_draft",
    "test_snippet_pane_failed_write_keeps_draft",
    "test_snippet_pane_no_change_closes_without_write",
]
