"""Shared helpers and constants for help modal keybinding sections."""

from typing import Literal

from ...keymaps import (
    BUILTIN_MODE_NAMES,
    KeymapRegistry,
    key_display_name,
    split_key_alternatives,
)
from ..numbered_link_keys import NUMBERED_LINK_HELP_KEYS

TabName = Literal["artifacts", "agents", "services"]

# Box dimensions for consistent formatting
BOX_WIDTH = 57  # Total box width in characters
CONTENT_WIDTH = 50  # Inner content width (BOX_WIDTH - borders)

# Type alias for binding sections
Sections = list[tuple[str, list[tuple[str, str]]]]
_Sections = Sections


def admin_center_opener_help_label() -> str:
    """Return the opener help summary for the active Admin Center catalog."""
    return "Admin Center: 1-8 jump, # back"


def prompt_input_section(km: KeymapRegistry) -> tuple[str, list[tuple[str, str]]]:
    """Build the composer section around the configured menu add key."""
    add_key = key_display_name(km.prompt_completion.add)
    add_rows = (
        [(f"{add_key} in + = == menus", "Add project/model, keep others")]
        if add_key
        else []
    )
    return (
        "Prompt Composer",
        [
            ("{{ }} / {% %}", "Jinja highlighting"),
            ("jinja chip", "Parse and unknown-var status"),
            ("{{ / {% / {#", "Auto-pair delimiters"),
            ("Ctrl+T / Ctrl+L", "Reveal/complete / accept"),
            ("Ctrl+F in + = == menus", "Accept, replacing the current"),
            *add_rows,
            ("Ctrl+G r", "Recent files"),
            ("Tab / Shift+Tab", "Snippet action else list shift"),
            ("<...>", "Complete raw placeholders"),
            ("Prompt Inputs", "Collect raw <...> on submit"),
            ("Ctrl+S in panel", "Apply values, don't launch"),
            ("g< / Ctrl+G <", "Fill placeholders, no launch"),
            ("Ctrl+L in panel", "Keep placeholder literal"),
            ("Ctrl+D in panel", "Delete saved completion entry"),
            ("#name / #!name", "Auto-open macro menu"),
            ("#m(k= / #m:", "Enum/bool value menu"),
            ("@", "Artifact kinds; Ctrl+T files"),
            ("%model: / %auto: / %effort:", "Auto-open directive values"),
            ("%model:@", "Model aliases only"),
            ("#arg type=model", "%model menu; typed form picker"),
            ("=alias / ==model", "Shortcut to %m alias/model"),
            ("%wait: / #fork:", "Complete agents, procs, @tribes"),
            ("#@ Ctrl+I", "Inline-expand macro"),
            ("#@ Ctrl+O", "Edit definition here (target)"),
            ("K", "Preview macro/skill/file/bead"),
            ("Ctrl+]", "Jump to macro/skill/file/bead"),
            ("K / Ctrl+] on glossary term", "Preview / jump to definition"),
            ("K / Ctrl+] on repo name", "Preview repo / open checkout"),
            ("K / Ctrl+] on bead ID", "Preview bead / full detail"),
            ("/ / ?", "Search prompt fwd/rev (NORMAL)"),
            ("n / N", "Repeat prompt search fwd/rev"),
            ("* / #", "Search word under cursor"),
            ("g* / g#", "... as substring"),
            ("d/ / d? + Enter", "Operate up to a search match"),
            ("dn / dN", "Operate to next/prev match"),
            ("Enter / Esc", "Confirm / cancel prompt search"),
            ("gf / Ctrl+G f", "Format current prompt"),
            ("gG / Ctrl+G G", "Glossary panel"),
            ("gm / Ctrl+G m", "Memory panel"),
            ("gT / Ctrl+G T", "Snippets panel"),
            ("g=", "Frontmatter panel"),
            ("q/Esc (panel)", "Return to originating pane"),
            ("gj/gk (panel)", "Top / bottom prompt pane"),
            ("Ctrl+S", "Stash pane (panel if empty)"),
            ("gs / Ctrl+G s", "Stash all panes"),
            ("gx / Ctrl+G x / Ctrl+G Ctrl+X", "Open mini-macro pane"),
            ("gt / Ctrl+G t / Ctrl+G Ctrl+T", "New/edit snippet pane"),
            ("gX / Ctrl+G X", "Open macro/snippet save panel"),
            ("gL / Ctrl+G L", "Save pane as local macro"),
            ("gw / Ctrl+G w", "Save to targeted macro"),
            ("Ctrl+G p / @", "Stashed prompts panel"),
            ("y (Stash)", "Copy highlighted prompt"),
            ("Enter", "Submit; chooser when needed"),
            ("g<enter>", "Submit current pane only"),
            ("gj / gk", "Focus prompt panes (NORMAL)"),
            ("gJ / gK", "Move prompt pane (NORMAL)"),
            ("g-", "Add prompt pane"),
        ],
    )


ADMIN_CENTER_TASKS_SECTION: tuple[str, list[tuple[str, str]]] = (
    "Admin Center Procs",
    [
        ("j / k", "Move through procs"),
        ("/", "Filter procs"),
        ("m", "Cycle monitor filter"),
        ("a", "Scope: this session / all"),
        ("K", "Kill selected running proc"),
        ("d / D", "Dismiss done / all done"),
        ("e / y", "Edit / copy proc output"),
        ("Enter", "Open the monitor's agent"),
        ("Ctrl+D / Ctrl+U, g / G", "Scroll output"),
    ],
)

ADMIN_CENTER_UPDATES_SECTION: tuple[str, list[tuple[str, str]]] = (
    "Admin Center Updates",
    [
        ("u", "Update SASE core + plugins"),
        ("A", "Update agent CLIs"),
        ("a", "Full sync all enabled agents repositories"),
        ("Space", "Mark plugin / agent CLI"),
        ("H", "CLI history: this / all"),
        ("r / o", "Refresh / offline mode"),
        ("f (Update panel)", "Open failure report"),
        ("u / d / y / q", "Report: open/dismiss/copy/close"),
        ("Ctrl+U/D, g / G", "Report scroll / top/bottom"),
    ],
)


def _primary_key_display(key: str) -> str:
    """Return the display form of a configured key's first alternative."""

    return key_display_name(split_key_alternatives(key)[0])


def admin_center_projects_section(
    km: KeymapRegistry,
) -> tuple[str, list[tuple[str, str]]]:
    """Build the Admin Center Projects keybinding section from configured keys."""

    p = km.projects
    d = _primary_key_display
    return (
        "Admin Center Projects",
        [
            (d(p.new_project), "Open the New Project wizard"),
            (f"{d(p.next_option)} / {d(p.prev_option)}", "Move through projects"),
            (d(p.focus_filter), "Filter the current sub-tab"),
            (
                f"{d(p.cycle_subtab_reverse)} / {d(p.cycle_subtab)}",
                "Previous / next sub-tab",
            ),
            (d(p.initialize_project), "Initialize marked or highlighted"),
            (d(p.initialize_all_projects), "Initialize every enabled project"),
            (
                f"{d(p.toggle_project_mark)} / {d(p.clear_project_marks)}",
                "Mark / unmark all",
            ),
            (f"{d(p.enable_project)} / {d(p.disable_project)}", "Enable / disable"),
            (d(p.set_current_project), "Make highlighted project current"),
            (d(p.default_project_action), "Default lifecycle action"),
            (d(p.reload), "Reload records or inventory"),
            (d(p.help), "Open Projects help"),
            (d(p.show_new_project), "Show hidden new project"),
        ],
    )


def admin_center_machines_section(
    km: KeymapRegistry,
) -> tuple[str, list[tuple[str, str]]]:
    """Build the Admin Center Machines keybinding section from configured keys."""

    from ..machines_pane import machines_help_bindings

    return ("Admin Center Machines", machines_help_bindings(km.machines))


def refresh_help_label() -> str:
    """Return the General-section label for the app-level refresh key."""
    return "Open Refresh panel"


def leader_full_history_help_rows(
    km: KeymapRegistry,
    *,
    refresh_action: str = "refresh",
) -> list[tuple[str, str]]:
    """Return the leader-mode refresh row, migrated onto the Refresh panel."""
    d = key_display_name
    return [(d(getattr(km.app, refresh_action)), refresh_help_label())]


def sk(keys: dict[str, str | dict[str, str]], name: str) -> str:
    """Extract a string value from a mode keys dict."""
    v = keys[name]
    assert isinstance(v, str)
    return v


_sk = sk


def key_sequence_display(*keys: str) -> str:
    """Format a prefix-mode sequence for readable help display."""
    parts = [key_display_name(key) for key in keys]
    if all(len(part) == 1 for part in parts):
        return "".join(parts)
    if len(parts) == 2 and len(parts[1]) == 1 and not parts[1].isalnum():
        return "".join(parts)
    return " ".join(parts)


def custom_mode_sections(km: KeymapRegistry) -> Sections:
    """Build help sections for user-defined (non-builtin) custom modes."""
    d = key_display_name
    sections: Sections = []
    for mode_name, mode in km.modes.items():
        if mode_name in BUILTIN_MODE_NAMES:
            continue
        display_name = mode_name.replace("_", " ").title()
        bindings: list[tuple[str, str]] = []
        for action_name, spec in mode.keys.items():
            if not isinstance(spec, dict):
                continue
            key = spec.get("key", "")
            desc = spec.get("description", action_name)
            bindings.append((key_sequence_display(mode.prefix, key), desc))
        if bindings:
            sections.append((f"{display_name} ({d(mode.prefix)})", bindings))
    return sections


def memory_panel_section(
    km: KeymapRegistry,
) -> tuple[str, list[tuple[str, str]]]:
    """Build the Memory panel keybinding section from configured keys."""
    d = key_display_name
    m = km.memory
    return (
        "Memory Panel",
        [
            ("gm / Ctrl+G m", "Open from prompt"),
            (f"{d(m.next_note)} / {d(m.prev_note)}", "Move through notes"),
            (f"{d(m.first_note)} / {d(m.last_note)}", "First / last note"),
            (d(m.filter_notes), "Filter notes"),
            (d(m.toggle_body_filter), "Match note bodies"),
            (f"{d(m.next_link)} / {d(m.prev_link)}", "Move link chip"),
            (d(m.follow_link), "Follow link"),
            (NUMBERED_LINK_HELP_KEYS, "Follow numbered chip"),
            (d(m.travel_back), "Walk back along trail"),
            (f"{d(m.next_scope)} / {d(m.prev_scope)}", "Cycle visible scope"),
            (d(m.pick_scope), "Pick a scope"),
            (d(m.add_note), "Add a note"),
            (d(m.edit_note), "Edit selected note"),
            (d(m.delete_note), "Delete selected note"),
            (d(m.publish), "Publish unpublished"),
            (d(m.open_source), "Open source in editor"),
            (d(m.copy_body), "Copy note body"),
            (d(m.help), "Panel-scoped help"),
            ("Esc", "Close and restore prompt"),
        ],
    )


def snippets_panel_section(
    km: KeymapRegistry,
) -> tuple[str, list[tuple[str, str]]]:
    """Build the Snippets panel keybinding section from configured keys."""
    d = key_display_name
    s = km.snippets
    return (
        "Snippets Panel",
        [
            ("gT / Ctrl+G T", "Open from prompt"),
            (f"{d(s.next_snippet)} / {d(s.prev_snippet)}", "Move through snippets"),
            (f"{d(s.first_snippet)} / {d(s.last_snippet)}", "First / last snippet"),
            (d(s.filter_snippets), "Filter triggers / sources"),
            (d(s.toggle_body_filter), "Match template bodies"),
            (f"{d(s.next_relation)} / {d(s.prev_relation)}", "Move relation chip"),
            (d(s.follow_relation), "Follow relation"),
            ("1-9", "Follow numbered chip"),
            (d(s.travel_back), "Walk back along trail"),
            (f"{d(s.next_project)} / {d(s.prev_project)}", "Cycle visible project"),
            (d(s.add_snippet), "Add a snippet"),
            (d(s.edit_snippet), "Edit selected snippet"),
            (d(s.delete_snippet), "Delete selected snippet"),
            ("space ←→ (form)", "Toggle Scope"),
            ("ctrl+g (form)", "Toggle Scope"),
            ("r (conflict)", "Reload digest, keep draft"),
            ("d (conflict)", "Review disk vs draft"),
            ("r (apply failed)", "Retry chezmoi apply"),
            (d(s.open_source), "Open source in editor"),
            (d(s.copy_template), "Copy raw template"),
            (d(s.help), "Panel-scoped help"),
            ("Esc", "Close and restore prompt"),
        ],
    )


_custom_mode_sections = custom_mode_sections


TAB_DISPLAY_NAMES = {
    "artifacts": "Artifacts",
    "agents": "Agents",
    "services": "Services",
}

# Column split indices for each tab (left column gets indices < split, right gets >= split)
COLUMN_SPLITS = {
    "artifacts": 11,  # Balance artifact panes + PR actions against modes/copy help.
    "agents": 3,  # Left: Navigation, Agent Actions, Workflow Folding; Right: rest
    "services": 3,  # Left: Navigation, BgCmds, Leader Mode; Right: rest
}
