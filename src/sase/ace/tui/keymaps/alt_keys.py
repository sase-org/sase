"""Name the Alt key behind a key event that arrives under another name.

Two things hide an Alt key. Textual reports the plain terminal bytes for Alt+F
and Alt+B as Ctrl+arrow word motion, and a Mac terminal types a symbol for
Option+letter unless it is told to treat Option as Alt.
"""

from __future__ import annotations

from textual.events import Key

# What the U.S. Mac layout types for Option+letter. Option+E, I, N, and U are
# dead keys: they type nothing until the next letter.
_MAC_OPTION_LETTERS = {
    "å": "a",
    "∫": "b",
    "ç": "c",
    "∂": "d",
    "ƒ": "f",
    "©": "g",
    "˙": "h",
    "∆": "j",
    "˚": "k",
    "¬": "l",
    "µ": "m",
    "ø": "o",
    "π": "p",
    "œ": "q",
    "®": "r",
    "ß": "s",
    "†": "t",
    "√": "v",
    "∑": "w",
    "≈": "x",
    "¥": "y",
    "Ω": "z",
}


def pressed_key(event: Key) -> str:
    """Return the event's Alt name when it has one, else ``event.key``.

    ``sase.tmux_driver`` adds that name for Alt+F and Alt+B. Textual's own
    aliases are ignored: they pair ``enter`` with ``ctrl+m`` and ``tab`` with
    ``ctrl+i``, which would match keys nobody pressed.
    """
    for alias in event.aliases:
        if alias.startswith("alt+"):
            return alias
    return event.key


def mac_option_key(character: str | None) -> str | None:
    """Return the Alt key for a symbol a U.S. Mac types, such as ``ƒ``.

    The symbols are ordinary text, so ask only where typing one is useless.
    """
    if character is None:
        return None
    letter = _MAC_OPTION_LETTERS.get(character)
    return None if letter is None else f"alt+{letter}"
