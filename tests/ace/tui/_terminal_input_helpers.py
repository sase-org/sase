"""Send raw terminal bytes to a test app the way the real driver would.

``pilot.press`` makes key events directly, so it cannot see how a terminal's
bytes are decoded. Use this for keys whose bytes matter, such as Alt+F.
"""

from __future__ import annotations

from typing import Any

from sase.tmux_driver import PasteSafeXTermParser


async def press_terminal_sequence(pilot: Any, sequence: str) -> None:
    """Send *sequence* through sase's terminal parser to the focused widget."""
    driver = pilot.app._driver
    assert driver is not None
    messages = list(PasteSafeXTermParser().feed(sequence))
    assert messages
    for message in messages:
        message.set_sender(pilot.app)
        driver.send_message(message)
    await pilot.pause()
