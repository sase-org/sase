"""Services tab keybinding sections for the help modal."""

from ...keymaps import KeymapRegistry, key_display_name
from .binding_common import (
    ADMIN_CENTER_TASKS_SECTION,
    ADMIN_CENTER_UPDATES_SECTION,
    admin_center_machines_section,
    prompt_input_section,
    admin_center_opener_help_label,
    admin_center_projects_section,
    Sections,
    custom_mode_sections,
    key_sequence_display,
    memory_panel_section,
    refresh_help_label,
    snippets_panel_section,
    sk,
)


def axe_bindings(km: KeymapRegistry) -> Sections:
    """Build keybinding sections for the Services tab."""
    d = key_display_name
    a = km.app
    lm = km.leader_mode
    bm = km.bang_mode
    cm = km.copy_mode

    axe_copy = cm.keys["axe"]
    assert isinstance(axe_copy, dict)
    link_follow_row = _link_follow_row(d(a.follow_artifact_link))

    sections: Sections = [
        (
            "Navigation",
            [
                (
                    f"{d(a.next_patch)} / {d(a.prev_patch)}",
                    "Cycle next / previous row in focused panel (wraps inside panel)",
                ),
                (d(a.jump_to_entry), "Jump to entry (' first/back stack)"),
                (
                    f"{d(a.jump_to_entry_fast)} / {d(a.jump_to_entry_forward)}",
                    "Jump stack back / forward",
                ),
                (d(a.jump_to_all_entries), "Jump to entry (all tabs, ` back)"),
                (
                    f"{d(a.next_chop_run)} / {d(a.prev_chop_run)}",
                    "Next / previous job run",
                ),
                (d(a.scroll_to_top), "Scroll to top"),
                (d(a.scroll_to_bottom), "Scroll to bottom"),
                (
                    f"{d(a.focus_next_service_panel)} / {d(a.focus_prev_service_panel)}",
                    "Jump into next / prev panel",
                ),
                (d(a.edit_query), "Edit search query"),
                *link_follow_row,
            ],
        ),
        (
            "Background Commands",
            [
                (d(a.start_custom_agent), "Run agent"),
                (d(a.start_last_vcs_macro_in_editor), "Edit last VCS macro"),
                (d(a.restore_prompt_stash), "Restore stashed prompt"),
                (d(a.show_agent_run_log), "Agent run log"),
                (d(a.open_agent_cleanup_panel), "Clear output"),
                (d(a.add_axe_item), "Add routine or job"),
                (d(a.run_workflow), "Run job, or re-run done bgcmd"),
                (d(a.edit_spec), "Edit routine or job config"),
                (
                    d(a.toggle_axe_description),
                    "Expand / collapse service, routine, or job description",
                ),
                (d(a.edit_panel), "Edit recorded job output"),
            ],
        ),
        (
            f"Leader Mode ({d(lm.prefix)})",
            [
                (
                    f"{d(lm.prefix)}{d(sk(lm.keys, 'repeat_last'))}",
                    "Repeat last leader command",
                ),
                (
                    key_sequence_display(lm.prefix, sk(lm.keys, "agent_home")),
                    "Run agent (home)",
                ),
                (f"{d(lm.prefix)}{d(sk(lm.keys, 'runners'))}", "Show runners info"),
                (
                    f"{d(lm.prefix)}{d(sk(lm.keys, 'prompt_history'))}",
                    "Prompt history (^k older)",
                ),
                (
                    f"{d(lm.prefix)} {d(sk(lm.keys, 'prompt_history_edit_first'))}",
                    "Edit first prompt history entry",
                ),
                (
                    f"{d(lm.prefix)}{d(sk(lm.keys, 'prompt_history_cancelled'))}",
                    "History +cancelled (^k older)",
                ),
                (
                    key_sequence_display(lm.prefix, sk(lm.keys, "open_prompt_stash")),
                    "Open stashed prompts panel",
                ),
                (
                    f"{d(lm.prefix)}{d(sk(lm.keys, 'models_panel'))}",
                    "Config > Launch",
                ),
                (
                    f"{d(lm.prefix)}{d(sk(lm.keys, 'models_panel'))} P",
                    "Usage pacing and hand over",
                ),
                (
                    f"{d(lm.prefix)}{d(sk(lm.keys, 'update_sase'))}",
                    "Update panel (SASE, providers)",
                ),
                (
                    f"{d(lm.prefix)}{d(sk(lm.keys, 'update_everything'))}",
                    "Update Everything (no confirmation)",
                ),
                (
                    f"{d(lm.prefix)}{d(sk(lm.keys, 'jump_to_last_error'))}",
                    "Jump to last error log",
                ),
            ],
        ),
        (
            f"Bang Mode ({d(bm.prefix)})",
            [
                (
                    f"{d(bm.prefix)}{d(sk(bm.keys, 'run_cmd'))}",
                    "Run background command",
                ),
                (
                    f"{d(bm.prefix)}{d(sk(bm.keys, 'toggle_axe'))}",
                    "Start / stop service host (or select process)",
                ),
                (
                    f"{d(bm.prefix)}{d(sk(bm.keys, 'toggle_service_enablement'))}",
                    "Enable / disable selected service",
                ),
                (
                    f"{d(bm.prefix)}{d(sk(bm.keys, 'mark_pr_origin'))}",
                    "Mark PR origin",
                ),
            ],
        ),
        (
            f"Copy Mode ({d(cm.prefix)})",
            [
                (d(cm.prefix), "Open Copy as… palette"),
                (f"{d(cm.prefix)}{d(axe_copy['visible'])}", "Copy visible output"),
                (f"{d(cm.prefix)}{d(axe_copy['full'])}", "Copy full output"),
                (f"{d(cm.prefix)}{d(axe_copy['snapshot'])}", "Copy sase tui snapshot"),
            ],
        ),
        (
            "Services Control",
            [
                (d(a.kill_agent), "Start / stop service (or kill command)"),
                (d(a.open_agent_cleanup_panel), "Clear output"),
                (d(a.stop_axe_and_quit), "Quit / restart / reboot menu"),
            ],
        ),
    ]
    # Insert custom mode sections before "General".
    sections.extend(custom_mode_sections(km))
    sections.append(prompt_input_section(km))
    sections.append(memory_panel_section(km))
    sections.append(snippets_panel_section(km))
    sections.append(ADMIN_CENTER_TASKS_SECTION)
    sections.append(admin_center_machines_section(km))
    sections.append(admin_center_projects_section(km))
    sections.append(ADMIN_CENTER_UPDATES_SECTION)
    sections.append(
        (
            "General",
            [
                (f"{d(a.next_tab)} / {d(a.prev_tab)}", "Switch tabs"),
                ("[ / ]", "Switch Keymaps / Guide"),
                (
                    d(a.start_agent_from_patch),
                    "Repeat last launched VCS macro",
                ),
                (
                    d(a.open_config_center),
                    admin_center_opener_help_label(),
                ),
                (d(a.show_help), "Show this help"),
                (d(a.show_notifications), "Notifications (d debugs row)"),
                (d(a.dismiss_toasts), "Dismiss toasts"),
                (d(a.refresh), refresh_help_label()),
                (d(a.quit), "Quit"),
                (d(a.open_command_palette), "Open command palette"),
                (d(a.open_command_line), "Open command line"),
            ],
        ),
    )
    return sections


def _link_follow_row(key: str) -> list[tuple[str, str]]:
    return [
        (f"{key}{key} / {key}1-9 / {key}0", "Follow link / open links panel"),
        ("⊘ / ↻", "Panel: dangling / needs reveal"),
    ]
