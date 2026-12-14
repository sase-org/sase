"""Widget tests for prompt-stack submit, stash, and cancel semantics.

Split facade: the tests now live in ``test_prompt_stack_submit_choice``,
``test_prompt_stack_submit_selected``, and ``test_prompt_stack_stash_cancel``
(shared helpers in ``_prompt_stack_submit_cancel_shared``). This module re-exports
the public names so the original import path keeps working. It collects no
tests itself.
"""

from __future__ import annotations

from tests.ace.tui.widgets.test_prompt_stack_stash_cancel import (
    test_ctrl_c_cancels_only_selected_pane_and_keeps_bar,
    test_ctrl_c_on_final_pane_cancels_whole_bar,
    test_ctrl_g_ctrl_c_cancel_all_preserves_frontmatter_macros,
    test_ctrl_g_ctrl_c_cancels_all_panes_from_insert,
    test_ctrl_g_ctrl_c_cancels_all_panes_from_normal,
    test_ctrl_g_ctrl_c_from_frontmatter_panel_cancels_all_panes,
    test_ctrl_s_is_noop_in_feedback_mode,
    test_ctrl_s_stashes_active_pane,
)
from tests.ace.tui.widgets.test_prompt_stack_submit_choice import (
    test_enter_on_multi_pane_pushes_submit_choice_modal,
    test_enter_on_targeted_single_pane_pushes_submit_choice_modal,
    test_enter_with_open_completion_pushes_submit_choice_modal,
    test_submit_choice_all_submits_whole_stack,
    test_submit_choice_cancel_cancels_without_mutating_stack,
    test_submit_choice_ctrl_s_is_inert,
    test_submit_choice_current_submits_selected_pane,
    test_targeted_multi_pane_choice_rows_include_launch_and_save,
    test_targeted_single_choice_save_as_posts_save_as_request,
    test_targeted_single_choice_send_submits_draft,
    test_targeted_single_choice_write_posts_write_request,
    test_targeted_submit_choice_dirty_copy_names_write_path,
    test_untargeted_multi_pane_choice_rows_count_the_stack,
)
from tests.ace.tui.widgets.test_prompt_stack_submit_selected import (
    test_consume_submitted_pane_noop_when_stack_replaced,
    test_consume_submitted_pane_removes_origin_and_enters_insert,
    test_ctrl_g_enter_submits_selected_pane_from_insert,
    test_ctrl_shift_s_no_longer_submits_selected_pane,
    test_enter_confirm_disabled_submits_single_pane_immediately,
    test_enter_confirm_disabled_submits_stack_active_pane,
    test_enter_on_empty_selected_pane_opens_submit_choice,
    test_enter_on_single_pane_opens_choice_then_confirms,
    test_g_enter_defers_pane_removal_until_consume,
    test_g_enter_drains_stack_one_pane_at_a_time,
    test_g_enter_on_single_pane_bar_submits_normally,
    test_g_enter_reattaches_frontmatter_to_single_pane_submit,
    test_g_enter_submits_selected_pane_and_keeps_bar,
)

__test__ = False

__all__ = [
    "test_consume_submitted_pane_noop_when_stack_replaced",
    "test_consume_submitted_pane_removes_origin_and_enters_insert",
    "test_ctrl_c_cancels_only_selected_pane_and_keeps_bar",
    "test_ctrl_c_on_final_pane_cancels_whole_bar",
    "test_ctrl_g_ctrl_c_cancel_all_preserves_frontmatter_macros",
    "test_ctrl_g_ctrl_c_cancels_all_panes_from_insert",
    "test_ctrl_g_ctrl_c_cancels_all_panes_from_normal",
    "test_ctrl_g_ctrl_c_from_frontmatter_panel_cancels_all_panes",
    "test_ctrl_g_enter_submits_selected_pane_from_insert",
    "test_ctrl_s_is_noop_in_feedback_mode",
    "test_ctrl_s_stashes_active_pane",
    "test_ctrl_shift_s_no_longer_submits_selected_pane",
    "test_enter_confirm_disabled_submits_single_pane_immediately",
    "test_enter_confirm_disabled_submits_stack_active_pane",
    "test_enter_on_empty_selected_pane_opens_submit_choice",
    "test_enter_on_multi_pane_pushes_submit_choice_modal",
    "test_enter_on_single_pane_opens_choice_then_confirms",
    "test_enter_on_targeted_single_pane_pushes_submit_choice_modal",
    "test_enter_with_open_completion_pushes_submit_choice_modal",
    "test_g_enter_defers_pane_removal_until_consume",
    "test_g_enter_drains_stack_one_pane_at_a_time",
    "test_g_enter_on_single_pane_bar_submits_normally",
    "test_g_enter_reattaches_frontmatter_to_single_pane_submit",
    "test_g_enter_submits_selected_pane_and_keeps_bar",
    "test_submit_choice_all_submits_whole_stack",
    "test_submit_choice_cancel_cancels_without_mutating_stack",
    "test_submit_choice_ctrl_s_is_inert",
    "test_submit_choice_current_submits_selected_pane",
    "test_targeted_multi_pane_choice_rows_include_launch_and_save",
    "test_targeted_single_choice_save_as_posts_save_as_request",
    "test_targeted_single_choice_send_submits_draft",
    "test_targeted_single_choice_write_posts_write_request",
    "test_targeted_submit_choice_dirty_copy_names_write_path",
    "test_untargeted_multi_pane_choice_rows_count_the_stack",
]
