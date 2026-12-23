"""Shared wrapping for authored prose, list items, and fenced code."""

from __future__ import annotations

import re
from collections.abc import Iterator

from rich.cells import cell_len, chop_cells
from rich.console import Console
from rich.text import Text

_TAB_CELLS = 4
# Below this many cells a hanging indent costs more room than it is worth.
_MIN_HANGING_CELLS = 12

_FENCE_RE = re.compile(r"\s*(?P<ticks>`{3,})(?P<info>[^`]*)$")
_LIST_MARKER_RE = re.compile(r"\s*(?:\d+(?:\.\d+)*\. |[-*] )(?:\[.\] )?")


def advance_fence(line: str, fence: str | None) -> tuple[bool, str | None]:
    """Return whether ``line`` is fenced code and the fence open after it."""
    if fence is not None:
        return True, None if _closes_fence(line, fence) else fence
    if match := _FENCE_RE.match(line):
        return True, match["ticks"]
    return False, None


def expanded_tabs(text: Text) -> Text:
    """Return ``text`` with tabs as spaces, copying only when it has any."""
    if "\t" in text.plain:
        text = text.copy()
        text.expand_tabs(_TAB_CELLS)
    return text


def list_marker_length(line: str) -> int:
    """Return how many leading characters a list marker takes in ``line``."""
    marker = _LIST_MARKER_RE.match(line)
    return marker.end() if marker is not None else 0


def wrap_hanging_text(
    text: Text,
    console: Console,
    width: int,
    *,
    hang: int = 0,
    min_hanging_cells: int = _MIN_HANGING_CELLS,
) -> Iterator[Text]:
    """Wrap one tab-free line at words, indenting continuations by ``hang``."""
    if cell_len(text.plain) <= width:
        yield text
        return
    if not hang or width - hang < min_hanging_cells:
        yield from text.wrap(console, width, overflow="fold")
        return
    head, body = text.divide([hang])
    for index, wrapped in enumerate(
        body.wrap(console, width - hang, overflow="fold"),
    ):
        yield (Text(" " * hang) if index else head).append_text(wrapped)


def fold_text_by_cells(text: Text, width: int) -> list[Text]:
    """Split one tab-free line every ``width`` cells, ignoring word breaks."""
    if cell_len(text.plain) <= width:
        return [text]
    offsets: list[int] = []
    offset = 0
    for chunk in chop_cells(text.plain, width)[:-1]:
        offset += len(chunk)
        if offset:
            offsets.append(offset)
    return list(text.divide(offsets))


def _closes_fence(line: str, fence: str) -> bool:
    stripped = line.strip()
    return set(stripped) == {"`"} and len(stripped) >= len(fence)


__all__ = [
    "advance_fence",
    "expanded_tabs",
    "fold_text_by_cells",
    "list_marker_length",
    "wrap_hanging_text",
]
