"""Public facade for Snippets panel action tests."""

from __future__ import annotations

from tests.ace.tui.modals._snippets_panel_actions_add_delete import (
    test_snippet_write_producer_is_registered,
    test_delete_subject_lists_backlinks_and_reveal,
    test_neighbor_trigger_after_delete_middle_and_last,
    test_valid_add_writes_through_engine_and_selects_trigger,
    test_edit_on_macro_opens_source,
    test_delete_selects_neighbor,
    test_conflict_retains_draft,
    test_footer_shows_conditional_delete,
)
from tests.ace.tui.modals._snippets_panel_actions_edit_conflicts import (
    test_edit_scope_change_moves_then_updates,
    test_edit_scope_only_calls_move_snippet,
    test_conflict_reload_keeps_draft_and_retries_with_disk_digest,
    test_conflict_review_retry_writes_with_fresh_digest,
    test_apply_failed_offers_one_key_retry,
    test_conflict_payload_retains_draft_scope_and_caret,
)

__all__ = [
    "test_snippet_write_producer_is_registered",
    "test_delete_subject_lists_backlinks_and_reveal",
    "test_neighbor_trigger_after_delete_middle_and_last",
    "test_valid_add_writes_through_engine_and_selects_trigger",
    "test_edit_on_macro_opens_source",
    "test_delete_selects_neighbor",
    "test_conflict_retains_draft",
    "test_footer_shows_conditional_delete",
    "test_edit_scope_change_moves_then_updates",
    "test_edit_scope_only_calls_move_snippet",
    "test_conflict_reload_keeps_draft_and_retries_with_disk_digest",
    "test_conflict_review_retry_writes_with_fresh_digest",
    "test_apply_failed_offers_one_key_retry",
    "test_conflict_payload_retains_draft_scope_and_caret",
]
