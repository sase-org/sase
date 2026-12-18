"""Tests for pane and modal keymap overrides during registry loading."""

import logging

import pytest

from sase.ace.tui.keymaps import GateModalKeymaps, load_keymap_registry


def test_statistics_pane_keys_can_be_overridden_independently() -> None:
    reg = load_keymap_registry(
        {
            "keymaps": {
                "statistics": {
                    "prev_view": "f12",
                    "next_view": "f11",
                    "select_view": "f13",
                    "cycle_range": "f10",
                    "cycle_range_reverse": "f9",
                    "custom_range": "f8",
                    "cycle_group": "f7",
                    "cycle_project_filter": "f6",
                    "cycle_project_filter_reverse": "f1",
                    "focus_macro": "home",
                    "clear_macro_focus": "end",
                    "scroll_down": "f5",
                    "scroll_up": "f4",
                    "refresh": "f3",
                    "help": "f2",
                }
            }
        }
    )

    assert reg.statistics.prev_view == "f12"
    assert reg.statistics.next_view == "f11"
    assert reg.statistics.select_view == "f13"
    assert reg.statistics.cycle_range == "f10"
    assert reg.statistics.cycle_range_reverse == "f9"
    assert reg.statistics.custom_range == "f8"
    assert reg.statistics.cycle_group == "f7"
    assert reg.statistics.cycle_project_filter == "f6"
    assert reg.statistics.cycle_project_filter_reverse == "f1"
    assert reg.statistics.focus_macro == "home"
    assert reg.statistics.clear_macro_focus == "end"
    assert reg.statistics.scroll_down == "f5"
    assert reg.statistics.scroll_up == "f4"
    assert reg.statistics.refresh == "f3"
    assert reg.statistics.help == "f2"


def test_duplicate_statistics_help_override_reverts_to_default(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        reg = load_keymap_registry({"keymaps": {"statistics": {"help": "r"}}})

    assert reg.statistics.help == "question_mark"
    assert "Duplicate statistics key" in caplog.text


def test_multiple_unbound_statistics_actions_do_not_conflict(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        reg = load_keymap_registry(
            {
                "keymaps": {
                    "statistics": {
                        "select_view": "unbound",
                        "jump_to_entry": "unbound",
                    }
                }
            }
        )

    assert reg.statistics.select_view == "unbound"
    assert reg.statistics.jump_to_entry == "unbound"
    assert "Duplicate statistics key" not in caplog.text


def test_gate_modal_keys_can_be_overridden_independently() -> None:
    reg = load_keymap_registry(
        {
            "keymaps": {
                "gate": {
                    "next_control": "down",
                    "previous_control": "up",
                    "toggle_option": "t",
                    "submit_primary": "a",
                    "submit_branch": "s",
                }
            }
        }
    )

    assert reg.gate == GateModalKeymaps(
        next_control="down",
        previous_control="up",
        toggle_option="t",
        submit_primary="a",
        submit_branch="s",
    )
    assert reg.gate.decision_next == "l,right"
    assert reg.gate.decision_prev == "h,left"
    assert reg.gate.decision_reset == "r"
    assert reg.gate.decision_reset_all == "R"
    assert reg.gate.decision_zoom == "z"


def test_memory_panel_keys_can_be_overridden_independently() -> None:
    reg = load_keymap_registry(
        {
            "keymaps": {
                "memory": {
                    "next_note": "down",
                    "prev_note": "up",
                    "filter_notes": "f12",
                    "next_scope": "f11",
                    "prev_scope": "f10",
                    "pick_scope": "f8",
                    "toggle_web": "space",
                    "next_strand": "f7",
                    "prev_strand": "f6",
                    "help": "f9",
                }
            }
        }
    )

    assert reg.memory.next_note == "down"
    assert reg.memory.prev_note == "up"
    assert reg.memory.filter_notes == "f12"
    assert reg.memory.next_scope == "f11"
    assert reg.memory.prev_scope == "f10"
    assert reg.memory.pick_scope == "f8"
    assert reg.memory.toggle_web == "space"
    assert reg.memory.next_strand == "f7"
    assert reg.memory.prev_strand == "f6"
    assert reg.memory.help == "f9"
    # Unoverridden fields keep their bundled defaults.
    assert reg.memory.add_note == "a"
    assert reg.memory.edit_note == "e"
    assert reg.memory.delete_note == "d"
    assert reg.memory.publish == "I"


def test_snippets_panel_keys_can_be_overridden_independently() -> None:
    reg = load_keymap_registry(
        {
            "keymaps": {
                "snippets": {
                    "next_snippet": "down",
                    "prev_snippet": "up",
                    "filter_snippets": "f12",
                    "next_project": "f11",
                    "prev_project": "f10",
                    "help": "f9",
                }
            }
        }
    )

    assert reg.snippets.next_snippet == "down"
    assert reg.snippets.prev_snippet == "up"
    assert reg.snippets.filter_snippets == "f12"
    assert reg.snippets.next_project == "f11"
    assert reg.snippets.prev_project == "f10"
    assert reg.snippets.help == "f9"
    assert reg.snippets.add_snippet == "a"
    assert reg.snippets.edit_snippet == "e"
    assert reg.snippets.delete_snippet == "d"


def test_memory_reserved_full_stop_reverts_to_default(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        reg = load_keymap_registry(
            {"keymaps": {"memory": {"toggle_body_filter": "full_stop"}}}
        )

    assert reg.memory.toggle_body_filter == "greater_than_sign"
    assert "Reserved key 'full_stop' for memory action" in caplog.text


def test_memory_custom_toggle_binding_is_kept() -> None:
    reg = load_keymap_registry({"keymaps": {"memory": {"toggle_body_filter": "colon"}}})

    assert reg.memory.toggle_body_filter == "colon"


def test_snippets_full_stop_toggle_is_not_reserved() -> None:
    reg = load_keymap_registry(
        {"keymaps": {"snippets": {"toggle_body_filter": "full_stop"}}}
    )

    assert reg.snippets.toggle_body_filter == "full_stop"


def test_duplicate_memory_help_override_reverts_to_default(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        reg = load_keymap_registry({"keymaps": {"memory": {"help": "r"}}})

    assert reg.memory.help == "question_mark"
    assert "Duplicate memory key" in caplog.text


def test_unknown_memory_action_is_ignored(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        reg = load_keymap_registry({"keymaps": {"memory": {"not_a_real_action": "x"}}})

    assert reg.memory.next_note == "j"
    assert "Unknown memory keymap action" in caplog.text


def test_duplicate_snippets_help_override_reverts_to_default(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        reg = load_keymap_registry({"keymaps": {"snippets": {"help": "r"}}})

    assert reg.snippets.help == "question_mark"
    assert "Duplicate snippets key" in caplog.text


def test_unknown_snippets_action_is_ignored(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        reg = load_keymap_registry(
            {"keymaps": {"snippets": {"not_a_real_action": "x"}}}
        )

    assert reg.snippets.next_snippet == "j"
    assert "Unknown snippets keymap action" in caplog.text
