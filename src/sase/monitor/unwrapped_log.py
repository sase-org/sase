"""The one log line that says a monitor ran without a ``sase tool run`` wrap.

The line is SASE's, not the command's, so a reader that shows captured output
splits it off. Kept free of supervisor imports for the TUI's render paths.
"""

from __future__ import annotations

import re

UNWRAPPED_LOG_PREFIX = "sase: running unwrapped"

_UNWRAPPED_FIRST_LINE = re.compile(
    rf"{re.escape(UNWRAPPED_LOG_PREFIX)} \([^\r\n]+\)(?:\r?\n|\Z)"
)


def format_unwrapped_log_line(reason: str) -> str:
    """Return the single self-explaining log line for an unwrapped monitor."""
    one_line = " ".join(str(reason).split())
    return f"{UNWRAPPED_LOG_PREFIX} ({one_line})\n"


def split_unwrapped_log_line(output: str) -> tuple[str | None, str]:
    """Return ``(notice, rest)``, splitting only a complete first-line notice."""
    match = _UNWRAPPED_FIRST_LINE.match(output)
    if match is None:
        return None, output
    return match.group(0).rstrip("\r\n"), output[match.end() :]


__all__ = [
    "UNWRAPPED_LOG_PREFIX",
    "format_unwrapped_log_line",
    "split_unwrapped_log_line",
]
