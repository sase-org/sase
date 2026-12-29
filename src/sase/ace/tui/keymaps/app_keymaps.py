"""Dataclasses for app-level and focused-pane keymaps."""

from dataclasses import dataclass


@dataclass
class AppKeymaps:
    """One field per configurable app-level action.

    No defaults -- all values must come from configuration files
    (``default_config.yml`` or user/plugin overrides). This ensures
    ``default_config.yml`` is the single source of truth for default
    keybindings and that adding a new field without a config entry is
    caught immediately at startup.
    """

    # Navigation
    next_patch: str
    prev_patch: str
    scroll_to_top: str
    scroll_to_bottom: str
    scroll_detail_down: str
    scroll_detail_up: str
    scroll_prompt_down: str
    scroll_prompt_up: str
    next_chop_run: str
    prev_chop_run: str
    next_deck_card: str
    prev_deck_card: str
    next_card_block: str
    prev_card_block: str
    next_deck: str
    prev_deck: str
    pick_deck: str
    cycle_deck_view: str
    toggle_deck_view_lock: str
    toggle_deck_split_below: str
    toggle_deck_split_right: str
    toggle_deck_focus: str
    toggle_deck_focus_reverse: str
    swap_deck_panel_next: str
    swap_deck_panel_prev: str
    close_deck_panel: str
    turn_deck_layout: str
    grow_deck_panel: str
    shrink_deck_panel: str
    toggle_node_panel: str
    # Tab switching
    next_tab: str
    prev_tab: str
    # Agent tabs. next/prev share ]/[ with the
    # Artifacts sub-tab cycle; availability is tab-disjoint.
    next_agents_tab: str
    prev_agents_tab: str
    pick_agents_tab: str
    cycle_artifacts_subtab: str
    cycle_artifacts_subtab_reverse: str
    # Artifacts split
    cycle_artifacts_split: str
    cycle_artifacts_split_reverse: str
    # Artifacts pane brief
    cycle_artifacts_description: str
    files_next_version: str
    files_prev_version: str
    pick_artifacts_project: str
    artifacts_load_more: str
    artifacts_unload: str
    # Stitches sub-tab
    stitches_next: str
    stitches_prev: str
    stitches_view_selected: str
    stitches_filters: str
    stitches_toggle_sdd: str
    stitches_cycle_merges: str
    stitches_toggle_all_projects: str
    stitches_fetch: str
    # Plans sub-tab
    plans_next: str
    plans_prev: str
    plans_view_selected: str
    plans_filters: str
    plans_approve: str
    plans_reject: str
    # Beads sub-tab
    beads_next: str
    beads_prev: str
    beads_view_selected: str
    beads_filters: str
    beads_expand: str
    beads_collapse: str
    beads_cycle_status: str
    beads_edit: str
    beads_add_note: str
    beads_toggle_note_audience: str
    beads_create: str
    beads_close: str
    beads_snooze: str
    beads_launch_work: str
    beads_open_bug: str
    beads_open_attachments: str
    start_bead_issue_mode: str
    # Files sub-tab
    files_next: str
    files_prev: str
    files_view_selected: str
    files_open_viewer: str
    files_open_external: str
    files_open_agent: str
    files_filters: str
    files_cycle_kind: str
    files_copy_path: str
    # Agents sub-tab
    agents_next: str
    agents_prev: str
    agents_revive: str
    agents_filters: str
    agents_refresh: str
    agents_retry: str
    continue_paused_agents: str
    connect_agent_machine: str
    setup_agent_machine: str
    retry_remote_agent: str
    view_remote_agent_content: str
    answer_remote_attention: str
    check_dispatch_launch_outcome: str
    # Patch actions
    patches_filters: str
    quit: str
    change_status: str
    run_workflow: str
    mail: str
    show_diff: str
    reword: str
    add_tag: str
    view_files: str
    jump_to_entry: str
    jump_to_entry_fast: str
    jump_to_entry_forward: str
    jump_to_all_entries: str
    jump_to_node: str
    edit_spec: str
    add_axe_item: str
    toggle_axe_description: str
    rename_cl: str
    # Patch edits
    edit_hooks: str
    mark_pr_origin: str
    # Proposals & sync
    accept_proposal: str
    rebase: str
    start_rewind: str
    sync: str
    refresh: str
    artifacts_copy_reference: str
    agents_copy_reference: str
    artifacts_link_marked: str
    # Fold / collapse
    hooks_or_collapse: str
    hooks_or_collapse_all: str
    expand_or_layout: str
    expand_all_folds: str
    # Marking
    toggle_mark: str
    clear_marks: str
    bulk_change_status: str
    save_marked_agents: str
    # Agent / axe
    kill_agent: str
    open_agent_cleanup_panel: str
    stop_axe_and_quit: str
    start_custom_agent: str
    start_agent_from_patch: str
    start_last_vcs_macro_in_editor: str
    restore_prompt_stash: str
    act_on_agent: str
    jump_to_agent_patch: str
    edit_panel: str
    show_agent_run_log: str
    view_agent_metadata: str
    open_artifact_files: str
    toggle_attempt_view: str
    toggle_agent_header: str
    toggle_agent_jump_panel: str
    toggle_hide_non_run_agents: str
    toggle_agent_unread: str
    edit_agent_tribe: str
    focus_next_agent_panel: str
    focus_prev_agent_panel: str
    focus_next_service_panel: str
    focus_prev_service_panel: str
    # Grouping controls
    choose_agent_grouping: str
    cycle_grouping_mode: str
    cycle_grouping_mode_reverse: str
    # Queries. Metadata-search start lives on leader_mode.keys.search_forward.
    edit_query: str
    search_reverse: str
    open_saved_query_picker: str
    start_saved_query_mode: str
    prev_query: str
    next_query: str
    # Display / misc
    show_help: str
    toggle_hide_reverted: str
    patches_toggle_reverted: str
    toggle_hide_submitted: str
    show_notifications: str
    open_config_center: str
    open_command_palette: str
    open_command_line: str
    dismiss_toasts: str
    # Workspace mode prefixes
    checkout: str
    start_checkout_mode: str
    open_tmux: str
    start_tmux_mode: str
    # Tree navigation prefixes
    start_ancestor_mode: str
    start_child_mode: str
    start_sibling_mode: str
    toggle_relation_panel: str
    follow_artifact_link: str
    # Mode activation prefixes
    start_fold_mode: str
    zoom_panel: str
    isolate_panels: str
    collapse_panel_folds: str
    collapse_all_panel_folds: str
    start_leader_mode: str
    start_bang_mode: str
    copy_tab_content: str

    @property
    def next_changespec(self) -> str:  # legacy compatibility alias
        """Legacy alias for :attr:`next_patch`."""
        return self.next_patch

    @next_changespec.setter  # legacy compatibility alias
    def next_changespec(self, value: str) -> None:  # legacy compatibility alias
        self.next_patch = value

    @property
    def prev_changespec(self) -> str:  # legacy compatibility alias
        """Legacy alias for :attr:`prev_patch`."""
        return self.prev_patch

    @prev_changespec.setter  # legacy compatibility alias
    def prev_changespec(self, value: str) -> None:  # legacy compatibility alias
        self.prev_patch = value

    @property
    def start_agent_from_changespec(self) -> str:  # legacy compatibility alias
        """Legacy alias for :attr:`start_agent_from_patch`."""
        return self.start_agent_from_patch

    @start_agent_from_changespec.setter  # legacy compatibility alias
    def start_agent_from_changespec(
        self, value: str
    ) -> None:  # legacy compatibility alias
        self.start_agent_from_patch = value

    @property
    def jump_to_agent_changespec(self) -> str:  # legacy compatibility alias
        """Legacy alias for :attr:`jump_to_agent_patch`."""
        return self.jump_to_agent_patch

    @jump_to_agent_changespec.setter  # legacy compatibility alias
    def jump_to_agent_changespec(
        self, value: str
    ) -> None:  # legacy compatibility alias
        self.jump_to_agent_patch = value


@dataclass
class ConfigHubKeymaps:
    """Focused-pane actions for the Admin Center Config hub."""

    select_subtab: str = "0"


@dataclass
class StatisticsPaneKeymaps:
    """Focused-pane actions for the Admin Center Statistics tab."""

    prev_view: str = "left_square_bracket"
    next_view: str = "right_square_bracket"
    select_view: str = "v,0"
    jump_to_entry: str = "apostrophe"
    cycle_range: str = "t"
    cycle_range_reverse: str = "T"
    custom_range: str = "c"
    cycle_group: str = "g"
    cycle_actor: str = "a"
    cycle_project_filter: str = "p"
    cycle_project_filter_reverse: str = "P"
    focus_macro: str = "m"
    clear_macro_focus: str = "X"
    next_row: str = "j,down,ctrl+n"
    prev_row: str = "up,ctrl+p"
    open_row: str = "enter"
    drill_up: str = "backspace"
    find_feature: str = "slash"
    copy_feature_id: str = "y"
    keep_feature: str = "k"
    later_feature: str = "l"
    cut_feature: str = "x"
    undo_feature_decision: str = "u"
    finish_footprint_review: str = "F"
    scroll_down: str = "ctrl+d"
    scroll_up: str = "ctrl+u"
    refresh: str = "r"
    help: str = "question_mark"


@dataclass
class ProjectsPaneKeymaps:
    """Focused actions shared by all three Admin Center Projects sub-tabs."""

    next_option: str = "j,down,ctrl+n"
    prev_option: str = "k,up,ctrl+p"
    new_project: str = "n"
    focus_filter: str = "slash"
    cycle_subtab: str = "right_square_bracket"
    cycle_subtab_reverse: str = "left_square_bracket"
    toggle_project_mark: str = "m"
    clear_project_marks: str = "u"
    edit_project_spec: str = "e"
    edit_project_aliases: str = "A"
    enable_project: str = "a"
    disable_project: str = "d"
    delete_project: str = "ctrl+d"
    force_current_state_change: str = "F"
    default_project_action: str = "enter"
    reload: str = "R"
    show_project_repos: str = "r"
    show_project_workspaces: str = "w"
    jump_to_entry: str = "apostrophe"
    pick_project: str = "p"
    clear_project_filter: str = "escape"
    set_current_project: str = "c"
    initialize_project: str = "i"
    initialize_all_projects: str = "I"
    help: str = "question_mark"
    show_new_project: str = "s"


@dataclass
class MachinesPaneKeymaps:
    """Focused actions for the Admin Center Machines tab."""

    next_option: str = "j,down,ctrl+n"
    prev_option: str = "k,up,ctrl+p"
    focus_filter: str = "slash"
    connect_machine: str = "c"
    check_status: str = "s"
    repair_machine: str = "r"
    rename_machine: str = "R"
    remove_machine: str = "x"
    show_agents: str = "enter"
    show_agents_filter: str = "f"
    copy_command: str = "y"
    reload: str = "U"


@dataclass
class ToolRunsPaneKeymaps:
    """Focused actions for the Admin Center Tools tab."""

    next_option: str = "j,down,ctrl+n"
    prev_option: str = "k,up,ctrl+p"
    focus_filter: str = "slash"
    cycle_subtab: str = "right_square_bracket"
    cycle_subtab_reverse: str = "left_square_bracket"
    toggle_scope: str = "A"
    focus_detail: str = "enter"
    jump_to_agent: str = "a"
    open_log: str = "v"
    copy_run_id: str = "y"
    stop_run: str = "s"
    run_tool: str = "r"
    reload: str = "R"


@dataclass
class CommandLineKeymaps:
    """Panel-scoped actions for the ``:`` Command Line panel."""

    toggle_full_height: str = "ctrl+t"
    clear_transcript: str = "ctrl+l"
    scroll_transcript_down: str = "ctrl+d"
    scroll_transcript_up: str = "ctrl+u"
    hide_panel: str = "escape"
    hop_to_palette: str = "semicolon"
    history_prev: str = "up"
    history_next: str = "down"
    history_search: str = "ctrl+r"
    block_next: str = "j,down"
    block_prev: str = "k,up"
    block_first: str = "g"
    block_last: str = "G,shift+g"
    block_toggle_expand: str = "o,enter"
    block_pager: str = "v"
    block_kill: str = "K,shift+k"
    block_rerun: str = "r"
    block_rerun_confirm: str = "R,shift+r"
    block_edit: str = "e"
    block_copy_output: str = "y"
    block_copy_command: str = "Y,shift+y"
    block_procs: str = "p"
    block_remove: str = "x"
    block_focus_input: str = "i,a,colon"


@dataclass
class PromptCompletionKeymaps:
    """Actions for the composer's project and model completion menus."""

    add: str = "alt+f"


@dataclass
class BeadNoteKeymaps:
    """Actions for the Add note dialog."""

    toggle_interrupt: str = "ctrl+r"


@dataclass
class GateModalKeymaps:
    """Focused actions shared by plan and custom gate modals."""

    next_control: str = "j"
    previous_control: str = "k"
    toggle_option: str = "space"
    submit_primary: str = "enter"
    submit_branch: str = "ctrl+s"
    open_inputs: str = "i"
    next_input: str = "tab"
    previous_input: str = "shift+tab"
    decision_next: str = "l,right"
    decision_prev: str = "h,left"
    decision_reset: str = "r"
    decision_reset_all: str = "R"
    decision_zoom: str = "z"


@dataclass
class MemoryPanelKeymaps:
    """Focused-pane actions for the Memory panel."""

    next_note: str = "j"
    prev_note: str = "k"
    first_note: str = "g"
    last_note: str = "G"
    toggle_web: str = "space"
    next_strand: str = "s"
    prev_strand: str = "S"
    scroll_body_down: str = "ctrl+d"
    scroll_body_up: str = "ctrl+u"
    filter_notes: str = "slash"
    toggle_body_filter: str = "greater_than_sign"
    next_link: str = "tab"
    prev_link: str = "shift+tab"
    follow_link: str = "enter,l"
    travel_back: str = "backspace,h"
    next_scope: str = "p"
    prev_scope: str = "P"
    pick_scope: str = "ctrl+p"
    add_note: str = "a"
    edit_note: str = "e"
    delete_note: str = "d"
    publish: str = "I"
    open_source: str = "o"
    open_viewer: str = "Z"
    open_history: str = "H"
    open_changes: str = "C"
    history_older: str = "("
    history_newer: str = ")"
    history_first: str = "{"
    history_now: str = "}"
    history_toggle_diff: str = "="
    history_timeline: str = "@"
    history_compare_base: str = "b"
    history_toggle_hidden: str = "full_stop"
    toggle_deleted: str = "D"
    mark_reviewed: str = "m"
    copy_body: str = "y"
    copy_source_path: str = "Y"
    refresh: str = "r"
    help: str = "question_mark"


@dataclass
class SnippetPanelKeymaps:
    """Focused-pane actions for the Snippets panel."""

    next_snippet: str = "j"
    prev_snippet: str = "k"
    first_snippet: str = "g"
    last_snippet: str = "G"
    scroll_template_down: str = "ctrl+d"
    scroll_template_up: str = "ctrl+u"
    filter_snippets: str = "slash"
    toggle_body_filter: str = "full_stop"
    next_relation: str = "tab"
    prev_relation: str = "shift+tab"
    follow_relation: str = "enter,l"
    travel_back: str = "backspace,h"
    next_project: str = "p"
    prev_project: str = "P"
    add_snippet: str = "a"
    edit_snippet: str = "e"
    delete_snippet: str = "d"
    open_source: str = "o"
    open_viewer: str = "Z"
    copy_template: str = "y"
    copy_source_path: str = "Y"
    refresh: str = "r"
    help: str = "question_mark"
