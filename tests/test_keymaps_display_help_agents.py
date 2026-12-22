"""Tests for sase's TUI Agents-tab help-modal bindings.

Covers Agents-tab-specific sections: zoom/isolation, digit member jumps,
tmux workspace chooser, save/dismiss/cleanup actions, wait badges, inline
metadata search, and hint-collapse fold bindings.
"""

from sase.ace.tui.keymaps import (
    key_display_name,
    leader_key_display,
    load_keymap_registry,
)
from sase.ace.tui.modals.help_modal.bindings import (
    agents_bindings,
    axe_bindings,
    cls_bindings,
)


def test_agents_help_describes_zoom_and_isolation_and_capital_h_collapsing() -> None:
    reg = load_keymap_registry({})
    agent_pairs = {
        (key, label)
        for _section, bindings in agents_bindings(reg)
        for key, label in bindings
    }

    assert ("l", "Expand fold / enter panel (❯)") in agent_pairs
    for jump_label in (
        "Clan → failed, stopped, running",
        "Session → monitor or failed turn",
    ):
        assert ("l", jump_label) in agent_pairs
        assert len(jump_label) <= 32
    assert ("h", "Up: workflow/session/clan/tribe") in agent_pairs
    assert ("h", "Collapse selected panel") in agent_pairs
    assert ("H", "Panel: collapse fold by hint key") in agent_pairs
    assert ("H", "Collapse selected workflow/session one level") in agent_pairs
    assert ("H", "Then remaining sase agents in scope") in agent_pairs
    assert ("H", "Then selected clan / group clans") in agent_pairs
    assert ("H", "Compact expanded LLM Calls detail") in agent_pairs
    assert ("Z", "Zoom deck (hides nodes)") in agent_pairs
    assert ("Ctrl+S", "Toggle node rail") in agent_pairs
    section_names = [name for name, _bindings in agents_bindings(reg)]
    assert "Zoom Modal" not in section_names
    node_rail_rows = dict(
        next(rows for name, rows in agents_bindings(reg) if name == "Node Rail")
    )
    assert node_rail_rows["?"] == "needs you — input or review"
    assert node_rail_rows["▶"] == "running"
    assert (
        "=",
        "Only panel ⇄ restore panels",
    ) in agent_pairs


def test_agents_help_lists_neighbor_digit_jumps() -> None:
    reg = load_keymap_registry({})
    agent_pairs = {
        (key, label)
        for _section, bindings in agents_bindings(reg)
        for key, label in bindings
    }
    cls_pairs = {
        (key, label)
        for _section, bindings in cls_bindings(reg)
        for key, label in bindings
    }

    assert ("0-9", "Jump numbered member/neighbor") in agent_pairs
    assert not any(key == "~" for key, _label in agent_pairs)
    assert ("< / > / ~", "Navigate to ancestor / child / sibling") in cls_pairs


def test_all_tab_help_guides_show_forward_jump_and_agents_metadata_sections() -> None:
    reg = load_keymap_registry({})
    cls_pairs = {
        (key, label)
        for _section, bindings in cls_bindings(reg)
        for key, label in bindings
    }
    agent_pairs = {
        (key, label)
        for _section, bindings in agents_bindings(reg)
        for key, label in bindings
    }
    axe_pairs = {
        (key, label)
        for _section, bindings in axe_bindings(reg)
        for key, label in bindings
    }

    jump_pair = ("Ctrl+O / Ctrl+Shift+O", "Jump stack back / forward")
    assert jump_pair in cls_pairs
    assert jump_pair in agent_pairs
    assert jump_pair in axe_pairs
    assert (
        "Ctrl+J / Ctrl+K",
        "Next / prev card (jumps in spread, pages when paged)",
    ) in agent_pairs
    assert not any(label == "Cycle metadata through top" for _key, label in cls_pairs)
    assert not any(label == "Cycle metadata through top" for _key, label in axe_pairs)


def test_agents_help_describes_tmux_workspace_chooser() -> None:
    reg = load_keymap_registry({})
    labels = {
        label for _section, bindings in agents_bindings(reg) for _key, label in bindings
    }

    assert "Tmux chooser (mark many)" in labels
    assert len("Tmux chooser (mark many)") <= 32
    assert "Tmux workspace chooser" not in labels
    assert "Tmux in agent workspace" not in labels
    assert "Tmux in primary workspace" in labels


def test_agents_help_lists_save_dismiss_marked_agents() -> None:
    reg = load_keymap_registry({})
    agent_pairs = {
        (key, label)
        for _section, bindings in agents_bindings(reg)
        for key, label in bindings
    }
    cls_pairs = {
        (key, label)
        for _section, bindings in cls_bindings(reg)
        for key, label in bindings
    }

    assert ("s", "Save/dismiss marked agents") in agent_pairs
    assert ("x", "Stop/clean row/panel/group/clan/marks") in agent_pairs
    assert ("S", "Bulk status change (marked Patches)") in cls_pairs


def test_agents_help_advertises_cleanup_panel() -> None:
    reg = load_keymap_registry({})
    agent_pairs = {
        (key, label)
        for _section, bindings in agents_bindings(reg)
        for key, label in bindings
    }

    assert ("X", "Open cleanup panel") in agent_pairs


def test_agents_help_documents_two_domain_wait_badges() -> None:
    sections = dict(agents_bindings(load_keymap_registry({})))
    badges = dict(sections["Waiting Badges"])

    assert badges["▶2 ✓1 ?1"] == "Agent wait counts"
    assert badges["○2 ◐1"] == "Bead wait counts"
    assert badges["▶1 ◐2"] == "Bead follows matching agent"
    assert badges["✓1 ●1"] == "Closed bead follows done agent"
    assert badges["◇1 ◈1"] == "Unmatched beads trail"
    assert badges["?1 ?2"] == "Unknown agent + bead"
    assert badges["?N"] == "Unknown agent or bead"
    assert badges["[beads] id ◐"] == "Bead wait target status"
    assert badges["⚐"] == "Waits on stranded work (bold) or a blocked bead (dim)"
    assert badges["⚐N"] == "Stranded/blocked bead targets in a count"
    assert "beads: id ✓" not in badges
    waves = dict(sections["Clan Waves"])
    assert waves["▲"] == "Stranded or blocked member needs you"


def test_agents_help_documents_inline_metadata_search() -> None:
    reg = load_keymap_registry({})
    sections = dict(agents_bindings(reg))
    filters_key = key_display_name(reg.app.agents_filters)

    assert sections["Agent Query"] == [
        (
            f"{key_display_name(reg.app.edit_query)} / {filters_key}",
            "Filter agents by query",
        ),
    ]
    assert sections["Deck Search"] == [
        (leader_key_display(reg, "search_forward"), "Start deck search forward"),
        ("Ctrl+R", "Reverse active search order"),
        ("n / N", "Next / previous match"),
        ("Enter / Esc / Ctrl+C", "Accept / cancel search query"),
        ("Esc / q", "Close committed search"),
        ("y / Y", "Yank selection/match / whole line"),
    ]


def test_agents_help_lists_grouping_picker_panel_layout_toggle() -> None:
    default_sections = dict(agents_bindings(load_keymap_registry({})))
    default_grouping = dict(default_sections["Grouping"])

    assert default_grouping["o"] == "Choose grouping"
    assert default_grouping["oo"] == "Panel layout (Split / Merged / All tabs)"

    rebound_sections = dict(
        agents_bindings(
            load_keymap_registry({"keymaps": {"app": {"choose_agent_grouping": "f12"}}})
        )
    )
    rebound_grouping = dict(rebound_sections["Grouping"])
    assert rebound_grouping["f12"] == "Choose grouping"
    assert rebound_grouping["f12 o"] == "Panel layout (Split / Merged / All tabs)"

    unbound_sections = dict(
        agents_bindings(
            load_keymap_registry(
                {"keymaps": {"app": {"choose_agent_grouping": "unbound"}}}
            )
        )
    )
    unbound_grouping = dict(unbound_sections["Grouping"])
    assert "Choose grouping" not in unbound_grouping.values()
    assert "Panel layout (Split / Merged / All tabs)" not in unbound_grouping.values()


def test_agents_help_lists_deck_picker_row() -> None:
    sections = dict(agents_bindings(load_keymap_registry({})))
    navigation = dict(sections["Navigation"])

    assert navigation["p"] == "Pick a deck; press it again for the last deck"
    assert (
        navigation["p P/M/F/T/N/R"]
        == "Show last deck or a deck in the other panel (decks)"
    )


def test_agents_help_deck_other_panel_row_follows_pick_deck_binding() -> None:
    rebound = dict(
        dict(
            agents_bindings(
                load_keymap_registry({"keymaps": {"app": {"pick_deck": "f12"}}})
            )
        )["Navigation"]
    )
    assert rebound["f12 M/F/T/N/R"] == "Show deck in other panel (decks)"

    unbound = dict(
        dict(
            agents_bindings(
                load_keymap_registry({"keymaps": {"app": {"pick_deck": "unbound"}}})
            )
        )["Navigation"]
    )
    assert "Show deck in other panel (decks)" not in unbound.values()
    assert "Show last deck or a deck in the other panel (decks)" not in unbound.values()


def test_help_modal_lists_collapse_fold_by_hint_with_configured_prefix() -> None:
    reg = load_keymap_registry(
        {
            "keymaps": {
                "modes": {
                    "leader_mode": {
                        "prefix": "semicolon",
                        "keys": {"collapse_fold_by_hint": "H"},
                    }
                }
            }
        }
    )
    pairs = {
        (key, label)
        for _section, bindings in agents_bindings(reg)
        for key, label in bindings
    }
    assert (";H", "Collapse fold by hint") in pairs
    assert (";H", "Row: tribe hints; panel: all") in pairs
