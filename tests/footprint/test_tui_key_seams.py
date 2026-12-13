"""Live and unit coverage for TUI keys that used to be lost or misfiled.

The tests live in private modules grouped by the seam they exercise. Keep this module as
an import and pytest collection facade for the original public path.
"""

from __future__ import annotations

from tests.footprint._tui_key_seams_support import Hits, hits
from tests.footprint._tui_key_seams_modes import (
    test_plan_approval_key_records_one_gate_hit,
    test_copy_as_picks_record_the_group_that_was_open,
    test_copy_key_reaching_the_app_does_not_count_the_pick_again,
    test_copy_pick_normalizes_its_group,
    test_shared_fold_key_records_the_field_the_tab_uses,
    test_fold_key_the_tab_ignores_records_nothing,
    test_command_line_keys_record_once_each,
    test_command_line_hop_to_palette_records_once,
    test_text_editing_and_focus_keys_record_nothing,
    test_framework_actions_are_skipped_but_configured_keys_are_kept,
    test_action_prefix_selects_the_target,
    test_skipped_action_still_consumes_the_mouse_flag,
    test_dialogs_without_a_scope_fall_back_to_app,
    test_scoped_key_note_needs_a_declared_scope,
)
from tests.footprint._tui_key_seams_panes import (
    test_tools_pane_key_handler_records_its_configured_keys,
    test_machines_pane_key_handler_records_the_filter_key,
    test_memory_timeline_hidden_key_is_recorded,
    test_projects_pane_keys_record_once_each,
    test_opening_a_list_entry_records_the_view_key,
)
from tests.footprint._tui_key_seams_handlers import (
    test_handler_records_the_command_it_runs,
    test_handler_that_does_nothing_records_nothing,
    test_inbox_pulse_records_only_a_real_return,
    test_enter_on_a_filter_with_no_rows_records_the_archive_it_opens,
    test_paging_key_inside_a_filter_is_recorded,
    test_saved_query_picker_records_only_a_picked_slot,
    test_filter_bar_click_and_paging_key_record_once_each,
    test_saved_query_pick_records_its_slot,
    test_panel_layout_pick_records_the_palette_command,
    test_app_is_the_default_scope_only_for_the_app,
)

__all__ = [
    "Hits",
    "hits",
    "test_plan_approval_key_records_one_gate_hit",
    "test_copy_as_picks_record_the_group_that_was_open",
    "test_copy_key_reaching_the_app_does_not_count_the_pick_again",
    "test_copy_pick_normalizes_its_group",
    "test_shared_fold_key_records_the_field_the_tab_uses",
    "test_fold_key_the_tab_ignores_records_nothing",
    "test_command_line_keys_record_once_each",
    "test_command_line_hop_to_palette_records_once",
    "test_text_editing_and_focus_keys_record_nothing",
    "test_framework_actions_are_skipped_but_configured_keys_are_kept",
    "test_action_prefix_selects_the_target",
    "test_skipped_action_still_consumes_the_mouse_flag",
    "test_dialogs_without_a_scope_fall_back_to_app",
    "test_scoped_key_note_needs_a_declared_scope",
    "test_tools_pane_key_handler_records_its_configured_keys",
    "test_machines_pane_key_handler_records_the_filter_key",
    "test_memory_timeline_hidden_key_is_recorded",
    "test_projects_pane_keys_record_once_each",
    "test_opening_a_list_entry_records_the_view_key",
    "test_handler_records_the_command_it_runs",
    "test_handler_that_does_nothing_records_nothing",
    "test_inbox_pulse_records_only_a_real_return",
    "test_enter_on_a_filter_with_no_rows_records_the_archive_it_opens",
    "test_paging_key_inside_a_filter_is_recorded",
    "test_saved_query_picker_records_only_a_picked_slot",
    "test_filter_bar_click_and_paging_key_record_once_each",
    "test_saved_query_pick_records_its_slot",
    "test_panel_layout_pick_records_the_palette_command",
    "test_app_is_the_default_scope_only_for_the_app",
]
