"""Naming the Alt key behind an event that arrives under another name."""

from __future__ import annotations

import string

import pytest
from textual.app import App, ComposeResult
from textual.events import Key
from textual.widgets import Input

from sase.ace.tui.keymaps import is_valid_key, mac_option_key, pressed_key
from sase.ace.tui.keymaps.alt_keys import _MAC_OPTION_LETTERS

from tests.ace.tui._terminal_input_helpers import press_terminal_sequence


def test_pressed_key_prefers_the_alt_name() -> None:
    event = Key("ctrl+right", None)
    assert pressed_key(event) == "ctrl+right"
    event.aliases.append("alt+f")
    assert pressed_key(event) == "alt+f"
    assert pressed_key(Key("alt+f", None)) == "alt+f"


@pytest.mark.parametrize("key", ["enter", "tab", "escape", "ctrl+j"])
def test_pressed_key_ignores_textual_aliases(key: str) -> None:
    event = Key(key, None)
    assert len(event.aliases) > 1
    assert pressed_key(event) == key


def test_option_symbols_cover_every_letter_but_the_dead_keys() -> None:
    letters = sorted(_MAC_OPTION_LETTERS.values())
    assert letters == sorted(set(string.ascii_lowercase) - set("einu"))
    for symbol, letter in _MAC_OPTION_LETTERS.items():
        key = mac_option_key(symbol)
        assert key == f"alt+{letter}"
        assert is_valid_key(key)


def test_ordinary_characters_are_not_option_symbols() -> None:
    assert mac_option_key(None) is None
    assert mac_option_key("") is None
    assert all(mac_option_key(chr(code)) is None for code in range(128))


class _InputApp(App[None]):
    def compose(self) -> ComposeResult:
        yield Input("alpha beta gamma")


async def test_alt_word_keys_still_move_by_word_in_a_plain_input() -> None:
    """``Input`` binds word motion to Ctrl+arrow only, so the key must stay."""
    app = _InputApp()
    async with app.run_test() as pilot:
        field = app.query_one(Input)
        field.cursor_position = 0
        await press_terminal_sequence(pilot, "\x1bf")
        forward = field.cursor_position
        await press_terminal_sequence(pilot, "\x1bb")
        back = field.cursor_position

        await press_terminal_sequence(pilot, "\x1b[1;5C")
        assert forward == field.cursor_position > 0
        assert back == 0
