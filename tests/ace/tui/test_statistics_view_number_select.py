"""Public import facade for Statistics view-picker navigation tests.

Pytest collects the focused modules directly; this facade preserves the original
module path for callers that import the public test functions.
"""

from __future__ import annotations

from tests.ace.tui.test_statistics_view_number_select_header import (
    test_responsive_header_hides_arrows_then_brand_and_protects_view_and_error,
)
from tests.ace.tui.test_statistics_view_number_select_jumps import (
    test_bare_digit_keeps_switching_admin_center_tabs,
    test_cancel_leaves_view_history_and_load_count_unchanged,
    test_cycling_tile_and_pager_clicks_share_selection_path,
    test_enter_selects_highlighted_last_or_current,
    test_openers_open_picker_and_digits_jump,
    test_repeat_jump_returns_to_previous_or_cancels,
    test_unassigned_zero_keeps_picker_open_and_double_zero_prefix,
    test_zero_four_and_v_four_jump_immediately,
)
from tests.ace.tui.test_statistics_view_number_select_keys import (
    test_burst_sequences_mount_picker_and_guard_custom_range,
    test_range_input_keeps_opener_keys_as_text,
    test_remapped_unbound_and_other_pane_keys,
    test_unbound_openers_letter_repeat_and_other_pane_isolation,
)
from tests.ace.tui.test_statistics_view_number_select_late_workers import (
    test_picker_cancel_and_commit_do_not_apply_late_projects_code,
    test_picker_commit_ignores_late_footprint_card_after_tab_change,
    test_unmounted_footprint_worker_cannot_overwrite_reopened_pane,
)
from tests.ace.tui.test_statistics_view_number_select_session import (
    test_browsing_picker_leaves_telemetry_and_load_count_unchanged,
    test_reopen_through_app_action_preserves_navigation_and_resets_scope,
    test_session_state_normalizes_and_bounds_recency,
)

__test__ = False

__all__ = [
    "test_bare_digit_keeps_switching_admin_center_tabs",
    "test_browsing_picker_leaves_telemetry_and_load_count_unchanged",
    "test_burst_sequences_mount_picker_and_guard_custom_range",
    "test_cancel_leaves_view_history_and_load_count_unchanged",
    "test_cycling_tile_and_pager_clicks_share_selection_path",
    "test_enter_selects_highlighted_last_or_current",
    "test_openers_open_picker_and_digits_jump",
    "test_picker_cancel_and_commit_do_not_apply_late_projects_code",
    "test_picker_commit_ignores_late_footprint_card_after_tab_change",
    "test_range_input_keeps_opener_keys_as_text",
    "test_remapped_unbound_and_other_pane_keys",
    "test_reopen_through_app_action_preserves_navigation_and_resets_scope",
    "test_repeat_jump_returns_to_previous_or_cancels",
    "test_responsive_header_hides_arrows_then_brand_and_protects_view_and_error",
    "test_session_state_normalizes_and_bounds_recency",
    "test_unassigned_zero_keeps_picker_open_and_double_zero_prefix",
    "test_unbound_openers_letter_repeat_and_other_pane_isolation",
    "test_unmounted_footprint_worker_cannot_overwrite_reopened_pane",
    "test_zero_four_and_v_four_jump_immediately",
]
