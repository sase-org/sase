"""Tests for keymap validation (duplicate keys, invalid keys)."""

import logging

import pytest

from sase.ace.tui.keymaps import (
    canonicalize_key_binding,
    footer_key_display,
    is_valid_key,
    key_display_name,
    load_keymap_registry,
)


# --- is_valid_key ---


def test_single_char_keys_accepted() -> None:
    """Single alphanumeric characters are valid keys."""
    assert is_valid_key("j")
    assert is_valid_key("Q")
    assert is_valid_key("1")


def test_valid_named_keys_accepted() -> None:
    """Named Textual keys and modifier combos are valid."""
    assert is_valid_key("full_stop")
    assert is_valid_key("ctrl+d")
    assert is_valid_key("ctrl+@")
    assert is_valid_key("ctrl+space")
    assert is_valid_key("ctrl+at")
    assert is_valid_key("ctrl+shift+o")
    assert is_valid_key("escape")
    assert is_valid_key("shift+tab")
    assert is_valid_key("enter")
    assert is_valid_key("f12")


def test_plus_key_spellings_accepted() -> None:
    """The ``+`` launcher key is valid by name, raw glyph, and Unicode name."""
    assert is_valid_key("plus")
    assert is_valid_key("+")
    assert is_valid_key("plus_sign")


def test_plus_aliases_canonicalize_to_plus() -> None:
    """Friendly ``+`` spellings normalize to Textual's ``plus`` key name."""
    assert canonicalize_key_binding("+") == "plus"
    assert canonicalize_key_binding("plus_sign") == "plus"
    assert canonicalize_key_binding("plus") == "plus"


def test_minus_key_spellings_accepted() -> None:
    """The ``-`` panel-fold-sweep key is valid by name and raw glyph."""
    assert is_valid_key("minus")
    assert is_valid_key("-")


def test_minus_alias_canonicalizes_to_minus() -> None:
    """The friendly ``-`` spelling normalizes to Textual's ``minus`` key name."""
    assert canonicalize_key_binding("-") == "minus"
    assert canonicalize_key_binding("minus") == "minus"


def test_alt_keys_accepted() -> None:
    """Alt is a modifier like Ctrl and Shift, and still needs a real key."""
    assert is_valid_key("alt+f")
    assert is_valid_key("alt+shift+f")
    assert not is_valid_key("alt+")
    assert not is_valid_key("alt+not_a_real_key")


def test_prompt_completion_add_key_overrides() -> None:
    """The add key takes any free key, including a printable one or none."""
    for configured, loaded in (
        ("alt+a", "alt+a"),
        ("ctrl+a", "ctrl+a"),
        ("+", "plus"),
        ("alt+f, ctrl+a", "alt+f,ctrl+a"),
        ("unbound", "unbound"),
    ):
        reg = load_keymap_registry(
            {"keymaps": {"prompt_completion": {"add": configured}}}
        )
        assert reg.prompt_completion.add == loaded


@pytest.mark.parametrize(
    "key", ["ctrl+f", "ctrl+l", "ctrl+n", "enter", "escape", "alt+a,ctrl+f", "nope"]
)
def test_prompt_completion_add_key_cannot_take_a_fixed_menu_key(
    key: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Taking over accept, move, submit, or dismiss reverts with a warning."""
    with caplog.at_level(logging.WARNING):
        reg = load_keymap_registry({"keymaps": {"prompt_completion": {"add": key}}})
    assert reg.prompt_completion.add == "alt+f"
    assert any("prompt_completion" in r.getMessage() for r in caplog.records)


def test_compound_key_alternatives_accepted() -> None:
    """Comma-separated Textual binding alternatives are valid."""
    assert is_valid_key("colon,semicolon")
    assert is_valid_key("ctrl+d,shift+tab")


def test_compound_key_with_invalid_alternative_rejected() -> None:
    """Every segment of a compound binding must be a valid key."""
    assert not is_valid_key("colon,not_a_real_key")
    assert not is_valid_key("colon,")
    assert not is_valid_key("colon,colon")
    assert not is_valid_key("ctrl+space,ctrl+@")


def test_ctrl_space_aliases_canonicalize_to_ctrl_at() -> None:
    """Readable Ctrl+Space spellings normalize to Textual's runtime key."""
    assert canonicalize_key_binding("ctrl+space") == "ctrl+@"
    assert canonicalize_key_binding("ctrl+at") == "ctrl+@"
    assert canonicalize_key_binding("colon, ctrl+space") == "colon,ctrl+@"


def test_empty_string_key_invalid() -> None:
    """Empty string is not a valid key and reverts to default."""
    reg = load_keymap_registry({"keymaps": {"app": {"next_patch": ""}}})
    assert reg.app.next_patch == "j"  # default


def test_invalid_key_reverts_to_default() -> None:
    """Nonsense key name reverts to default."""
    reg = load_keymap_registry({"keymaps": {"app": {"next_patch": "not_a_real_key"}}})
    assert reg.app.next_patch == "j"


def test_invalid_key_logs_warning(caplog: pytest.LogCaptureFixture) -> None:
    """Invalid key triggers a log warning."""
    with caplog.at_level(logging.WARNING):
        load_keymap_registry({"keymaps": {"app": {"next_patch": "not_a_real_key"}}})
    assert any("Invalid key" in r.message for r in caplog.records)


# --- Duplicate key detection ---


def test_duplicate_app_keys_reverts_to_default() -> None:
    """Override that conflicts with a default key reverts."""
    # next_patch overridden to "q" clashes with quit's default "q".
    reg = load_keymap_registry({"keymaps": {"app": {"next_patch": "q"}}})
    assert reg.app.next_patch == "j"  # reverted to default
    assert reg.app.quit == "q"  # unchanged


def test_duplicate_app_keys_logs_warning(caplog: pytest.LogCaptureFixture) -> None:
    """Duplicate key conflict triggers a log warning."""
    with caplog.at_level(logging.WARNING):
        load_keymap_registry({"keymaps": {"app": {"next_patch": "q"}}})
    assert any("Duplicate key" in r.message for r in caplog.records)


def test_stale_app_search_forward_override_is_ignored(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The former app-level metadata-search slot is not a live shortcut."""
    with caplog.at_level(logging.WARNING):
        reg = load_keymap_registry(
            {
                "keymaps": {
                    "app": {
                        "search_forward": "f12",
                        "edit_query": "f11",
                    }
                }
            }
        )

    assert not hasattr(reg.app, "search_forward")
    assert reg.app.edit_query == "f11"
    assert "stale app keymap action 'search_forward'" in caplog.text
    assert "leader_mode.keys.search_forward" in caplog.text


def test_contextual_open_external_actions_may_share_a_custom_key() -> None:
    """Beads and Files open-externally actions are pane-disjoint."""
    reg = load_keymap_registry(
        {
            "keymaps": {
                "app": {
                    "beads_open_bug": "f11",
                    "files_open_external": "f11",
                }
            }
        }
    )

    assert reg.app.beads_open_bug == "f11"
    assert reg.app.files_open_external == "f11"


def test_all_panel_fold_sweep_shares_underscore_with_next_query_by_default(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The default registry load emits no duplicate-key warning for underscore."""
    with caplog.at_level(logging.WARNING):
        reg = load_keymap_registry({})

    assert reg.app.next_query == "underscore"
    assert reg.app.collapse_all_panel_folds == "underscore"
    assert not any("Duplicate key" in r.message for r in caplog.records)


def test_contextual_all_panel_fold_sweep_may_share_next_querys_key() -> None:
    """Agents-only sweep and Artifacts-only query history are pane-disjoint."""
    reg = load_keymap_registry(
        {
            "keymaps": {
                "app": {
                    "next_query": "f10",
                    "collapse_all_panel_folds": "f10",
                }
            }
        }
    )

    assert reg.app.next_query == "f10"
    assert reg.app.collapse_all_panel_folds == "f10"


def test_agent_header_toggle_may_share_custom_key_with_each_d_owner() -> None:
    """The header toggle keeps its exemption against every tab-disjoint owner."""
    for partner in ("show_diff", "toggle_axe_description", "stitches_toggle_sdd"):
        reg = load_keymap_registry(
            {"keymaps": {"app": {"toggle_agent_header": "f11", partner: "f11"}}}
        )
        assert reg.app.toggle_agent_header == "f11"
        assert getattr(reg.app, partner) == "f11"


def test_agent_header_toggle_explicit_d_override_keeps_exemption(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Pinning the header toggle to ``d`` does not warn about its tab owners."""
    with caplog.at_level(logging.WARNING):
        reg = load_keymap_registry({"keymaps": {"app": {"toggle_agent_header": "d"}}})
    assert reg.app.toggle_agent_header == "d"
    assert not any("Duplicate key" in r.message for r in caplog.records)


def test_agent_header_toggle_collision_with_unrelated_action_reverts() -> None:
    """A header-toggle override that hits an unrelated default reverts."""
    reg = load_keymap_registry({"keymaps": {"app": {"toggle_agent_header": "q"}}})
    assert reg.app.toggle_agent_header == "d"
    assert reg.app.quit == "q"


def test_jump_panel_toggle_may_share_custom_key_with_each_dot_owner() -> None:
    """The jump toggle keeps its exemption against every tab-disjoint `.` owner."""
    for partner in ("toggle_hide_reverted", "toggle_relation_panel"):
        reg = load_keymap_registry(
            {"keymaps": {"app": {"toggle_agent_jump_panel": "f11", partner: "f11"}}}
        )
        assert reg.app.toggle_agent_jump_panel == "f11"
        assert getattr(reg.app, partner) == "f11"


def test_jump_panel_toggle_explicit_full_stop_override_keeps_exemption(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Pinning the jump toggle to ``.`` does not warn about its tab owners."""
    with caplog.at_level(logging.WARNING):
        reg = load_keymap_registry(
            {"keymaps": {"app": {"toggle_agent_jump_panel": "full_stop"}}}
        )
    assert reg.app.toggle_agent_jump_panel == "full_stop"
    assert not any("Duplicate key" in r.message for r in caplog.records)


def test_agents_refresh_and_run_workflow_may_share_a_custom_key() -> None:
    """Agents refresh and Artifacts/Axe run are tab-disjoint."""
    reg = load_keymap_registry(
        {
            "keymaps": {
                "app": {
                    "agents_refresh": "f9",
                    "run_workflow": "f9",
                }
            }
        }
    )

    assert reg.app.agents_refresh == "f9"
    assert reg.app.run_workflow == "f9"


def test_agents_retry_and_refresh_may_share_a_custom_key() -> None:
    """Agents retry and Artifacts/Axe refresh are tab-disjoint."""
    reg = load_keymap_registry(
        {
            "keymaps": {
                "app": {
                    "agents_retry": "f8",
                    "refresh": "f8",
                }
            }
        }
    )

    assert reg.app.agents_retry == "f8"
    assert reg.app.refresh == "f8"


def test_agents_retry_collision_with_unrelated_action_reverts() -> None:
    """An Agents retry override that hits an unrelated default reverts."""
    reg = load_keymap_registry({"keymaps": {"app": {"agents_retry": "q"}}})
    assert reg.app.agents_retry == "R"
    assert reg.app.quit == "q"


def test_both_overrides_duplicate_revert_both() -> None:
    """Two user overrides mapping to the same key both revert."""
    reg = load_keymap_registry(
        {
            "keymaps": {
                "app": {
                    "next_patch": "Z",
                    "prev_patch": "Z",
                },
            },
        }
    )
    assert reg.app.next_patch == "j"  # default
    assert reg.app.prev_patch == "k"  # default


def test_jump_forward_and_job_run_remain_independently_configurable() -> None:
    reg = load_keymap_registry(
        {
            "keymaps": {
                "app": {
                    "prev_chop_run": "ctrl+x",
                    "jump_to_entry_forward": "ctrl+y",
                }
            }
        }
    )

    assert reg.app.prev_chop_run == "ctrl+x"
    assert reg.app.jump_to_entry_forward == "ctrl+y"


def test_compound_key_conflict_reverts_override() -> None:
    """A key inside a compound binding conflicts like a normal app key."""
    reg = load_keymap_registry({"keymaps": {"app": {"next_patch": "semicolon"}}})
    assert reg.app.open_command_palette == "semicolon"
    assert reg.app.next_patch == "j"


def test_compound_key_conflict_logs_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Compound-key duplicate conflicts emit the existing duplicate warning."""
    with caplog.at_level(logging.WARNING):
        load_keymap_registry({"keymaps": {"app": {"next_patch": "semicolon"}}})
    assert any("Duplicate key" in r.message for r in caplog.records)


def test_statistics_key_can_overlap_global_app_key() -> None:
    """Scoped Statistics keys do not participate in global app conflicts."""
    reg = load_keymap_registry({"keymaps": {"statistics": {"cycle_group": "q"}}})

    assert reg.statistics.cycle_group == "q"
    assert reg.app.quit == "q"


def test_duplicate_statistics_keys_revert_overrides() -> None:
    reg = load_keymap_registry(
        {
            "keymaps": {
                "statistics": {
                    "prev_view": "f12",
                    "next_view": "f12",
                }
            }
        }
    )

    assert reg.statistics.prev_view == "left_square_bracket"
    assert reg.statistics.next_view == "right_square_bracket"


def test_reverse_statistics_range_key_collision_reverts_override() -> None:
    reg = load_keymap_registry(
        {"keymaps": {"statistics": {"cycle_range_reverse": "t"}}}
    )

    assert reg.statistics.cycle_range == "t"
    assert reg.statistics.cycle_range_reverse == "T"


def test_reverse_statistics_project_key_collision_reverts_override() -> None:
    reg = load_keymap_registry(
        {"keymaps": {"statistics": {"cycle_project_filter_reverse": "p"}}}
    )

    assert reg.statistics.cycle_project_filter == "p"
    assert reg.statistics.cycle_project_filter_reverse == "P"


def test_clear_macro_focus_key_collision_reverts_override() -> None:
    reg = load_keymap_registry({"keymaps": {"statistics": {"clear_macro_focus": "m"}}})

    assert reg.statistics.focus_macro == "m"
    assert reg.statistics.clear_macro_focus == "X"


def test_invalid_statistics_key_reverts_to_default() -> None:
    reg = load_keymap_registry(
        {"keymaps": {"statistics": {"refresh": "not_a_real_key"}}}
    )

    assert reg.statistics.refresh == "r"


def test_duplicate_gate_keys_revert_overrides() -> None:
    reg = load_keymap_registry(
        {
            "keymaps": {
                "gate": {
                    "next_control": "f12",
                    "previous_control": "f12",
                }
            }
        }
    )

    assert reg.gate.next_control == "j"
    assert reg.gate.previous_control == "k"


def test_memory_key_can_overlap_global_app_key() -> None:
    """Scoped Memory panel keys do not participate in global app conflicts."""
    reg = load_keymap_registry({"keymaps": {"memory": {"refresh": "q"}}})

    assert reg.memory.refresh == "q"
    assert reg.app.quit == "q"


def test_duplicate_memory_keys_revert_overrides() -> None:
    reg = load_keymap_registry(
        {
            "keymaps": {
                "memory": {
                    "next_note": "f12",
                    "prev_note": "f12",
                }
            }
        }
    )

    assert reg.memory.next_note == "j"
    assert reg.memory.prev_note == "k"


def test_invalid_memory_key_reverts_to_default() -> None:
    reg = load_keymap_registry({"keymaps": {"memory": {"refresh": "not_a_real_key"}}})

    assert reg.memory.refresh == "r"


def test_snippets_key_can_overlap_global_app_key() -> None:
    """Scoped Snippets panel keys do not participate in global app conflicts."""
    reg = load_keymap_registry({"keymaps": {"snippets": {"refresh": "q"}}})

    assert reg.snippets.refresh == "q"
    assert reg.app.quit == "q"


def test_duplicate_snippets_keys_revert_overrides() -> None:
    reg = load_keymap_registry(
        {
            "keymaps": {
                "snippets": {
                    "next_snippet": "f12",
                    "prev_snippet": "f12",
                }
            }
        }
    )

    assert reg.snippets.next_snippet == "j"
    assert reg.snippets.prev_snippet == "k"


def test_invalid_snippets_key_reverts_to_default() -> None:
    reg = load_keymap_registry({"keymaps": {"snippets": {"refresh": "not_a_real_key"}}})

    assert reg.snippets.refresh == "r"


def test_projects_key_can_overlap_global_app_key() -> None:
    """Scoped Projects pane keys do not participate in global app conflicts."""
    reg = load_keymap_registry({"keymaps": {"projects": {"toggle_project_mark": "q"}}})

    assert reg.projects.toggle_project_mark == "q"
    assert reg.app.quit == "q"


def test_duplicate_projects_keys_revert_overrides() -> None:
    reg = load_keymap_registry(
        {
            "keymaps": {
                "projects": {
                    "toggle_project_mark": "f12",
                    "clear_project_marks": "f12",
                }
            }
        }
    )

    assert reg.projects.toggle_project_mark == "m"
    assert reg.projects.clear_project_marks == "u"


def test_invalid_projects_key_reverts_to_default() -> None:
    reg = load_keymap_registry(
        {"keymaps": {"projects": {"set_current_project": "not_a_real_key"}}}
    )

    assert reg.projects.set_current_project == "c"


def test_custom_mode_prefix_conflicts_with_compound_app_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Custom mode prefixes compare against each key in a compound app binding."""
    with caplog.at_level(logging.WARNING):
        load_keymap_registry(
            {
                "keymaps": {
                    "modes": {
                        "my_mode": {
                            "prefix": "semicolon",
                            "keys": {
                                "do_thing": {
                                    "key": "t",
                                    "shell": "echo hi",
                                },
                            },
                        },
                    },
                }
            }
        )
    assert any("prefix 'semicolon' conflicts" in r.message for r in caplog.records)


def test_split_keys_validate_and_display() -> None:
    """The deck-split keys are valid by name and raw glyph, and show glyphs."""
    assert is_valid_key("backslash")
    assert is_valid_key("vertical_line")
    assert is_valid_key("\\")
    assert is_valid_key("|")
    assert key_display_name("backslash") == "\\"
    assert key_display_name("vertical_line") == "|"
    assert footer_key_display("backslash") == "\\"
    assert footer_key_display("vertical_line") == "|"


def test_split_key_glyphs_canonicalize_to_key_names() -> None:
    """Raw ``\\`` and ``|`` spellings normalize to Textual's key names."""
    assert canonicalize_key_binding("\\") == "backslash"
    assert canonicalize_key_binding("|") == "vertical_line"
    assert canonicalize_key_binding("backslash") == "backslash"
    assert canonicalize_key_binding("vertical_line") == "vertical_line"


def test_curly_bracket_keys_validate_and_display() -> None:
    """The split-ratio keys validate by name and show real glyphs."""
    assert is_valid_key("left_curly_bracket")
    assert is_valid_key("right_curly_bracket")
    assert key_display_name("left_curly_bracket") == "{"
    assert key_display_name("right_curly_bracket") == "}"


def test_quotation_mark_key_validates_and_displays() -> None:
    """The Node Finder key validates by name and raw glyph, and shows as ``"``."""
    assert is_valid_key("quotation_mark")
    assert is_valid_key('"')
    assert key_display_name("quotation_mark") == '"'
    assert footer_key_display("quotation_mark") == '"'


def test_quotation_mark_glyph_canonicalizes_to_key_name() -> None:
    """The raw ``"`` spelling normalizes to Textual's key name."""
    assert canonicalize_key_binding('"') == "quotation_mark"
    assert canonicalize_key_binding("quotation_mark") == "quotation_mark"


def test_swap_next_raw_greater_than_override_is_accepted() -> None:
    """A raw ``>`` swap override is accepted, not reverted with a warning."""
    reg = load_keymap_registry({"keymaps": {"app": {"swap_deck_panel_next": ">"}}})
    assert reg.app.swap_deck_panel_next == "greater_than_sign"


def test_swap_pair_is_tab_disjoint() -> None:
    """The swap/ancestor-child pairs share keys across disjoint tabs."""
    from sase.ace.tui.keymaps.registry_app import _CONTEXTUAL_APP_DUPLICATES

    assert frozenset({"swap_deck_panel_prev", "start_ancestor_mode"}) in (
        _CONTEXTUAL_APP_DUPLICATES
    )
    assert frozenset({"swap_deck_panel_next", "start_child_mode"}) in (
        _CONTEXTUAL_APP_DUPLICATES
    )
