"""Default keybindings for sase's TUI app."""

import os

from textual.binding import Binding, BindingType

# Default bindings for AceApp. These are overridden at runtime by the keymap
# registry (see keymaps/ module), but serve as the fallback definition.
DEFAULT_BINDINGS: list[BindingType] = [
    Binding("j", "next_patch", "Next", show=False),
    Binding("k", "prev_patch", "Previous", show=False),
    Binding("q", "quit", "Quit", show=False),
    Binding("s", "change_status", "Status", show=False),
    Binding("r", "run_workflow", "Run", show=False),
    Binding("r", "agents_refresh", "Refresh", show=False),
    Binding("M", "mail", "Mail", show=False),
    Binding("d", "show_diff", "Diff", show=False),
    Binding("w", "reword", "Reword", show=False),
    Binding("W", "add_tag", "Add Tag", show=False),
    Binding("v", "view_files", "View", show=False),
    Binding("apostrophe", "jump_to_entry", "Jump to Entry", show=False),
    Binding("ctrl+o", "jump_to_entry_fast", "Fast Jump", show=False),
    Binding("ctrl+shift+o", "jump_to_entry_forward", "Forward Jump", show=False),
    Binding("grave_accent", "jump_to_all_entries", "Jump All", show=False),
    Binding("quotation_mark", "jump_to_node", "Jump to Node", show=False),
    Binding(
        "h",
        "hooks_or_collapse",
        "Parent / Collapse or Jump Panel/Fold",
        show=False,
    ),
    Binding(
        "H",
        "hooks_or_collapse_all",
        "Collapse Selected Workflow/Session / Scoped Agent Nodes/Clans/Groups / Hint Panel Fold / Compact LLM Calls / All",
        show=False,
    ),
    Binding("f", "patches_filters", "Patch Filters", show=False),
    Binding("F", "edit_hooks", "Edit Hooks", show=False),
    Binding("o", "choose_agent_grouping", "Choose Grouping", show=False),
    Binding("o", "cycle_grouping_mode", "Cycle Grouping", show=False),
    Binding("O", "cycle_grouping_mode_reverse", "Cycle Grouping Rev", show=False),
    Binding("z", "start_fold_mode", "Fold", show=False),
    Binding("Z", "zoom_panel", "Zoom Detail", show=False),
    Binding("=", "isolate_panels", "Only/Restore Panels", show=False),
    Binding("-", "collapse_panel_folds", "Collapse/Restore Panel Folds", show=False),
    Binding(
        "_",
        "collapse_all_panel_folds",
        "Collapse/Restore All Panel Folds",
        show=False,
    ),
    Binding("A", "plans_approve", "Approve Plan", show=False),
    Binding("A", "accept_proposal", "Accept", show=False),
    Binding("b", "rebase", "Rebase", show=False),
    Binding("R", "start_rewind", "Rewind", show=False),
    Binding("T", "open_tmux", "Tmux", show=False),
    Binding("t", "start_tmux_mode", "Tmux Mode", show=False),
    Binding("C", "checkout", "Checkout", show=False),
    Binding("c", "start_checkout_mode", "Checkout Mode", show=False),
    # Note: "!" binding removed - use "A" then "@" to mark ready to mail
    Binding("R", "refresh", "Refresh", show=False),
    Binding("R", "agents_retry", "Retry", show=False),
    Binding("b", "continue_paused_agents", "Continue Paused Agents", show=False),
    Binding("Y", "sync", "Sync", show=False),
    Binding("slash", "edit_query", "Edit Query", show=False),
    Binding("ctrl+r", "search_reverse", "Reverse Search Order", show=False),
    Binding("e", "edit_spec", "Edit Spec", show=False),
    Binding("a", "add_axe_item", "Add AXE Item", show=False),
    Binding("d", "toggle_axe_description", "Toggle AXE Description", show=False),
    Binding("ctrl+d", "scroll_detail_down", "Scroll Down", show=False),
    Binding("ctrl+u", "scroll_detail_up", "Scroll Up", show=False),
    Binding("ctrl+f", "scroll_prompt_down", "Scroll Prompt Down", show=False),
    Binding("ctrl+f", "toggle_deck_focus", "Focus Next Deck Panel", show=False),
    Binding(
        "ctrl+b", "toggle_deck_focus_reverse", "Focus Previous Deck Panel", show=False
    ),
    Binding(
        "ctrl+shift+f,greater_than_sign",
        "swap_deck_panel_next",
        "Swap Deck Panel Next",
        show=False,
    ),
    Binding(
        "ctrl+shift+b,less_than_sign",
        "swap_deck_panel_prev",
        "Swap Deck Panel Previous",
        show=False,
    ),
    Binding("ctrl+shift+d,ctrl+x", "close_deck_panel", "Close Deck Panel", show=False),
    Binding("ctrl+t", "turn_deck_layout", "Turn Deck Layout", show=False),
    Binding("ctrl+b", "scroll_prompt_up", "Scroll Prompt Up", show=False),
    Binding("ctrl+j", "artifacts_load_more", "Load More", show=False),
    Binding("ctrl+k", "artifacts_unload", "Unload", show=False),
    # Tab switching
    Binding("tab", "next_tab", "Next Tab", show=False, priority=True),
    Binding("shift+tab", "prev_tab", "Prev Tab", show=False, priority=True),
    Binding(
        "right_square_bracket",
        "cycle_artifacts_subtab",
        "Next Artifact",
        show=False,
    ),
    Binding(
        "left_square_bracket",
        "cycle_artifacts_subtab_reverse",
        "Previous Artifact",
        show=False,
    ),
    Binding(
        "right_square_bracket",
        "next_agents_tab",
        "Next Agent Tab",
        show=False,
    ),
    Binding(
        "left_square_bracket",
        "prev_agents_tab",
        "Previous Agent Tab",
        show=False,
    ),
    Binding(
        "right_curly_bracket",
        "cycle_artifacts_split",
        "Wider Artifact List",
        show=False,
    ),
    Binding(
        "left_curly_bracket",
        "cycle_artifacts_split_reverse",
        "Narrower Artifact List",
        show=False,
    ),
    Binding("right_curly_bracket", "grow_deck_panel", "Grow Deck Panel", show=False),
    Binding("left_curly_bracket", "shrink_deck_panel", "Shrink Deck Panel", show=False),
    Binding("right_parenthesis", "next_card_block", "Newer Card Block", show=False),
    Binding("left_parenthesis", "prev_card_block", "Older Card Block", show=False),
    Binding(
        "D",
        "cycle_artifacts_description",
        "Pane Description",
        show=False,
    ),
    Binding(
        "right_parenthesis",
        "files_next_version",
        "Next File Version",
        show=False,
    ),
    Binding(
        "left_parenthesis",
        "files_prev_version",
        "Previous File Version",
        show=False,
    ),
    Binding("p", "pick_artifacts_project", "Project Scope", show=False),
    # Zero-provider fallback; build_app_bindings() rebuilds these from the
    # live, provider-aware descriptors at runtime.
    Binding("1", "show_artifacts_digit(1)", "Show Agents", show=False),
    Binding("2", "show_artifacts_digit(2)", "Show Commits", show=False),
    Binding("3", "show_artifacts_digit(3)", "Show Patches", show=False),
    Binding("4", "show_artifacts_digit(4)", "Show Beads", show=False),
    Binding("5", "show_artifacts_digit(5)", "Show Files", show=False),
    # Stitches sub-tab actions.
    Binding("j", "stitches_next", "Next Commit", show=False),
    Binding("k", "stitches_prev", "Previous Commit", show=False),
    Binding("enter", "stitches_view_selected", "View Commit", show=False),
    Binding("y", "stitches_copy_sha", "Copy Commit SHA", show=False),
    Binding("f", "stitches_filters", "Commit Filters", show=False),
    Binding("d", "stitches_toggle_sdd", "Toggle Commit Sidecars", show=False),
    Binding("s", "stitches_cycle_merges", "Cycle Merge Visibility", show=False),
    Binding(
        "a",
        "stitches_toggle_all_projects",
        "Toggle All Projects",
        show=False,
    ),
    Binding("F", "stitches_fetch", "Fetch Commits", show=False),
    Binding("R", "stitches_refresh", "Refresh Commits", show=False),
    # Plans sub-tab actions.
    Binding("j", "plans_next", "Next Plan", show=False),
    Binding("k", "plans_prev", "Previous Plan", show=False),
    Binding("enter", "plans_view_selected", "View Plan", show=False),
    Binding("f", "plans_filters", "Plan Filters", show=False),
    Binding("X", "plans_reject", "Reject Plan", show=False),
    Binding("R", "plans_refresh", "Refresh Plans", show=False),
    # Beads sub-tab actions.
    Binding("j", "beads_next", "Next Bead", show=False),
    Binding("k", "beads_prev", "Previous Bead", show=False),
    Binding("enter", "beads_view_selected", "View Bead", show=False),
    Binding("f", "beads_filters", "Bead Filters", show=False),
    Binding("l", "beads_expand", "Expand Epic", show=False),
    Binding("h", "beads_collapse", "Collapse Epic", show=False),
    Binding("s", "beads_cycle_status", "Cycle Bead Status", show=False),
    Binding("e", "beads_edit", "Edit Bead", show=False),
    Binding("N", "beads_add_note", "Add Bead Note", show=False),
    Binding("ctrl+t", "beads_toggle_note_audience", "Toggle Note Audience", show=False),
    Binding("n", "beads_create", "Create Task Bead", show=False),
    Binding("c", "beads_close", "Close / Reopen Bead", show=False),
    Binding("z", "beads_snooze", "Snooze Bead", show=False),
    Binding("w", "beads_launch_work", "Launch / resolve stranded", show=False),
    Binding("E", "beads_open_bug", "Open Linked Issue", show=False),
    Binding("O", "beads_open_attachments", "Open Attachments", show=False),
    Binding("y", "beads_copy_bug", "Copy Linked Issue", show=False),
    Binding("b", "start_bead_issue_mode", "Bead Issue Mode", show=False),
    Binding("R", "beads_refresh", "Refresh Beads", show=False),
    # Files sub-tab actions.
    Binding("j", "files_next", "Next Artifact File", show=False),
    Binding("k", "files_prev", "Previous Artifact File", show=False),
    Binding("enter", "files_view_selected", "View Artifact File", show=False),
    Binding("Z", "files_open_viewer", "Open in Rich Viewer", show=False),
    Binding("E", "files_open_external", "Open Externally", show=False),
    Binding("a", "files_open_agent", "Open Producing Agent", show=False),
    Binding("f", "files_filters", "Artifact File Filters", show=False),
    Binding("s", "files_cycle_kind", "Cycle Kind Filter", show=False),
    Binding("y", "files_copy_reference", "Copy Reference", show=False),
    Binding("Y", "files_copy_path", "Copy Stored Path", show=False),
    Binding("R", "files_refresh", "Refresh Artifact Files", show=False),
    # Agents sub-tab actions.
    Binding("j", "agents_next", "Next Agent", show=False),
    Binding("k", "agents_prev", "Previous Agent", show=False),
    Binding("w", "agents_revive", "Revive Agent", show=False),
    Binding("f", "agents_filters", "Agent Filters", show=False),
    # Agent cleanup on Agents; clear output on AXE.
    Binding("X", "open_agent_cleanup_panel", "Agent Cleanup", show=False),
    Binding("Q", "stop_axe_and_quit", "Quit / Restart / Reboot", show=False),
    # Agent workflow (all tabs) - shows project/Patch selection modals
    Binding("plus", "start_custom_agent", "Run Agent", show=False),
    # Repeat last launched VCS macro (all tabs)
    Binding(
        "space", "start_agent_from_patch", "Run Agent (Last VCS Macro)", show=False
    ),
    Binding(
        "ctrl+g",
        "start_last_vcs_macro_in_editor",
        "Edit Last VCS Macro",
        show=False,
    ),
    # Global prompt-stash restore (pop-and-load), reachable from every tab.
    Binding("at", "restore_prompt_stash", "Restore Prompt Stash", show=False),
    # Bang mode prefix (all tabs) - !x = toggle axe, !! = run bgcmd
    Binding("exclamation_mark", "start_bang_mode", "Bang Mode", show=False),
    # Marking (Patches view only)
    Binding("m", "toggle_mark", "Mark", show=False),
    Binding("n", "rename_cl", "Rename", show=False),
    Binding("u", "clear_marks", "Unmark All", show=False),
    Binding("S", "bulk_change_status", "Bulk Status", show=False),
    Binding("s", "save_marked_agents", "Save Marked Agents", show=False),
    Binding("i", "show_notifications", "Notifications", show=False),
    Binding("x", "kill_agent", "Kill", show=False),
    Binding("l", "expand_or_layout", "Expand / Enter Panel", show=False),
    Binding("L", "expand_all_folds", "Toggle Tribe Fold / Expand All", show=False),
    Binding("a", "open_artifact_files", "Artifact Files", show=False),
    Binding("D", "toggle_attempt_view", "Attempt View", show=False),
    Binding("d", "toggle_agent_header", "Toggle Agent Header", show=False),
    Binding("full_stop", "toggle_agent_jump_panel", "Toggle Jump Panel", show=False),
    Binding("I", "toggle_hide_non_run_agents", "Show/Hide Non-Run Agents", show=False),
    Binding("U", "toggle_agent_unread", "Toggle Agent Unread", show=False),
    Binding("N", "edit_agent_tribe", "Edit Agent Tribe", show=False),
    # Tribe-driven side-panel focus cycling (agents tab)
    Binding("J", "focus_next_agent_panel", "Next Panel", show=False),
    Binding("K", "focus_prev_agent_panel", "Prev Panel", show=False),
    # Services tab side panels
    Binding("J", "focus_next_service_panel", "Next Panel", show=False),
    Binding("K", "focus_prev_service_panel", "Prev Panel", show=False),
    # Copy to clipboard (patches tab - % followed by key)
    Binding("percent_sign", "copy_tab_content", "Copy", show=False),
    # Scroll to top/bottom (Axe tab)
    Binding("g", "scroll_to_top", "Top", show=False),
    Binding("G", "scroll_to_bottom", "Bottom", show=False),
    # SASE Admin Center (config editor + macro browser)
    Binding("number_sign", "open_config_center", "SASE Admin Center", show=False),
    Binding("question_mark", "show_help", "Help", show=False),
    # Query history navigation
    Binding("circumflex_accent", "prev_query", "Prev Query", show=False),
    Binding("underscore", "next_query", "Next Query", show=False),
    Binding(
        "asterisk",
        "open_saved_query_picker",
        "Saved Queries",
        show=False,
    ),
    Binding("0", "start_saved_query_mode", "Saved Query Slots", show=False),
    # Ancestor/child/sibling navigation
    Binding("<", "start_ancestor_mode", "Ancestor", show=False),
    Binding(">", "start_child_mode", "Child", show=False),
    Binding("~", "start_sibling_mode", "Sibling", show=False),
    Binding("full_stop", "toggle_relation_panel", "Relations Panel", show=False),
    Binding("dollar_sign", "follow_artifact_link", "Follow Link", show=False),
    # Hide/show reverted/submitted
    Binding("full_stop", "toggle_hide_reverted", "Toggle Reverted", show=False),
    Binding("X", "patches_toggle_reverted", "Toggle Reverted", show=False),
    Binding("x", "toggle_hide_submitted", "Toggle Submitted", show=False),
    # Leader mode (for quick shortcuts)
    Binding("comma", "start_leader_mode", "Leader", show=False),
    # Job-run cycling (Services tab)
    Binding("ctrl+n", "next_chop_run", "Next Job Run", show=False),
    Binding("ctrl+p", "prev_chop_run", "Previous Job Run", show=False),
    # Deck navigation (agents tab)
    Binding("ctrl+j", "next_deck_card", "Next Deck Card", show=False),
    Binding("ctrl+k", "prev_deck_card", "Previous Deck Card", show=False),
    Binding("ctrl+n", "next_deck", "Next Deck", show=False),
    Binding("ctrl+p", "prev_deck", "Previous Deck", show=False),
    Binding("p", "pick_deck", "Pick Deck", show=False),
    Binding("P", "cycle_deck_view", "Cycle Deck View", show=False),
    Binding("B", "toggle_deck_view_lock", "Toggle Deck View Lock", show=False),
    Binding("backslash", "toggle_deck_split_below", "Split Deck Below", show=False),
    Binding("vertical_line", "toggle_deck_split_right", "Split Deck Right", show=False),
    Binding("ctrl+s", "toggle_node_panel", "Toggle Node Rail", show=False),
    Binding("E", "edit_panel", "Edit Panel / Job Output", show=False),
    # Context-aware Enter: review gate, jump to Patch, or choose (agents tab)
    Binding("enter", "act_on_agent", "Act on agent", show=False),
    Binding("V", "show_agent_run_log", "Agent Run Log", show=False),
    Binding("V", "view_agent_metadata", "Agent Metadata", show=False),
    Binding("ctrl+l", "dismiss_toasts", "Dismiss Toasts", show=False),
]


# Opt-in developer keybind for the leak-snapshot probe. Only attached
# when ``SASE_ACE_DEBUG_LEAKS=1`` is set so production users don't see
# the binding in help output. Wired to ``action_debug_leak_snapshot``
# defined on ``EventRefreshMixin``.
if os.environ.get("SASE_ACE_DEBUG_LEAKS") == "1":
    DEFAULT_BINDINGS.append(
        Binding("f12", "debug_leak_snapshot", "Leak Snapshot", show=False)
    )
