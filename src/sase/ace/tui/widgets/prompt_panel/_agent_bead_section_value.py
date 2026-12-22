"""Railed, quietly tinted values for promoted BEAD-lane sections."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, RenderResult
from rich.text import Text

from ...models.agent_associated_plan import BeadSectionSummary
from ._agent_context_common import COLOR_TRUNCATION, count_phrase

BEAD_FOLD_HINT = "zz to show"
BEAD_SECTION_DIGEST_LINES = 12
_RAIL = "│ "
_TAB_CELLS = 4
# Below this many cells a hanging indent costs more room than it is worth.
_MIN_HANGING_CELLS = 12

_METADATA_LINE_RE = re.compile(r"[A-Z][a-z]+: \S")
_METADATA_KEY_RE = re.compile(r"(?:^| · )(?P<key>[A-Z][a-z]+:)(?= )")
_LOCATOR_LINE_RE = re.compile(
    r"(?P<key>[A-Z][a-z]+:) (?P<locator>\S.*?#\^\S+)(?P<trail> · .*)?$"
)
_HEADING_RE = re.compile(r"[A-Z][a-z]+(?: [a-z]+){0,3}:$")
_RETIRED_HEADING_RE = re.compile(r"Retired\b")
_FENCE_RE = re.compile(r"\s*(?P<ticks>`{3,})(?P<info>[^`]*)$")
_LIST_MARKER_RE = re.compile(r"\s*(?:\d+(?:\.\d+)*\. |[-*] )(?:\[.\] )?")


@dataclass(frozen=True, slots=True)
class _SectionLine:
    """One authored line; ``literal`` lines never take a hanging indent."""

    text: Text
    literal: bool = False


@dataclass(frozen=True, slots=True)
class BeadSectionValue:
    """One section value that re-wraps behind a continuous accent rail."""

    section: BeadSectionSummary
    digest: bool

    @property
    def logical_text(self) -> Text:
        """Return the authored lines without the rail, for text consumers."""
        text = Text("\n").join(line.text for line in self._visible_lines())
        if hidden := self._hidden_line_count():
            text.append("\n")
            text.append_text(_more_lines_text(hidden))
        return text

    def __rich_console__(
        self,
        console: Console,
        options: ConsoleOptions,
    ) -> RenderResult:
        width = max(1, options.max_width - cell_len(_RAIL))
        for line in self._visible_lines():
            for wrapped in _wrap_line(line, console, width):
                row = Text(no_wrap=True)
                row.append(_RAIL, style=self.section.accent_color)
                row.append_text(wrapped)
                yield row
        if hidden := self._hidden_line_count():
            yield _more_lines_text(hidden)

    def _hidden_line_count(self) -> int:
        if not self.digest:
            return 0
        return max(0, len(self.section.lines) - BEAD_SECTION_DIGEST_LINES)

    def _visible_lines(self) -> tuple[_SectionLine, ...]:
        lines = self.section.lines
        if self.digest:
            lines = lines[:BEAD_SECTION_DIGEST_LINES]
        return tuple(_tinted_lines(lines, accent_color=self.section.accent_color))


def bead_section_is_foldable(section: BeadSectionSummary) -> bool:
    """Return whether the resting fold level hides part of ``section``."""
    return len(section.lines) > BEAD_SECTION_DIGEST_LINES


def _more_lines_text(hidden: int) -> Text:
    return Text(
        f"+{count_phrase(hidden, 'more line')} ({BEAD_FOLD_HINT})",
        style=COLOR_TRUNCATION,
    )


def _tinted_lines(
    lines: tuple[str, ...],
    *,
    accent_color: str,
) -> Iterator[_SectionLine]:
    """Style structure quietly and leave the request itself at full contrast.

    Every line comes back verbatim: only spans are added. Metadata is styled
    in the opening block alone, so prose such as ``Note: ...`` further down
    keeps its contrast.
    """
    fence: str | None = None
    preamble = True
    retired = False
    after_blank = True
    for line in lines:
        text = Text(line)
        base_style = "dim" if retired else ""
        if fence is not None or (match := _FENCE_RE.match(line)):
            if fence is None:
                assert match is not None
                fence = match["ticks"]
            elif _closes_fence(line, fence):
                fence = None
            text.stylize(base_style)
            yield _SectionLine(text, literal=True)
            preamble = after_blank = False
            continue
        if _HEADING_RE.match(line):
            if after_blank:
                retired = _RETIRED_HEADING_RE.match(line) is not None
            text.stylize("bold dim" if retired else "bold")
            preamble = False
        elif preamble and _METADATA_LINE_RE.match(line):
            _tint_metadata(text, accent_color=accent_color)
        else:
            text.stylize(base_style)
        after_blank = not line.strip()
        preamble = preamble and not after_blank
        yield _SectionLine(text)


def _closes_fence(line: str, fence: str) -> bool:
    stripped = line.strip()
    return set(stripped) == {"`"} and len(stripped) >= len(fence)


def _tint_metadata(text: Text, *, accent_color: str) -> None:
    if match := _LOCATOR_LINE_RE.match(text.plain):
        text.stylize("dim", *match.span("key"))
        text.stylize(accent_color, *match.span("locator"))
        text.stylize("dim", *match.span("trail"))
        return
    for match in _METADATA_KEY_RE.finditer(text.plain):
        text.stylize("dim", *match.span("key"))


def _wrap_line(line: _SectionLine, console: Console, width: int) -> Iterator[Text]:
    """Wrap one authored line, aligning list continuations with their text."""
    text = line.text
    if "\t" in text.plain:
        text = text.copy()
        text.expand_tabs(_TAB_CELLS)
    if cell_len(text.plain) <= width:
        yield text
        return
    marker = None if line.literal else _LIST_MARKER_RE.match(text.plain)
    hang = marker.end() if marker is not None else 0
    if not hang or width - hang < _MIN_HANGING_CELLS:
        yield from text.wrap(console, width, overflow="fold")
        return
    head, body = text.divide([hang])
    for index, wrapped in enumerate(
        body.wrap(console, width - hang, overflow="fold"),
    ):
        yield (Text(" " * hang) if index else head).append_text(wrapped)
