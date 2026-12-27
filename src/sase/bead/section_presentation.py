"""Promoted task-type sections, resolved and drawn the same way everywhere.

The TUI's BEAD lane and the launch-time clan card both show a task's request as
quietly tinted lines behind a colored rail. This module owns that look and the
section lookup behind it, and stays free of TUI imports so a summary script can
use it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from rich.cells import cell_len
from rich.console import Console
from rich.text import Text

from sase.bead.model import Issue
from sase.task_type_presentation import task_type_presentation
from sase.task_types import render_task_type_sections, task_type_section_parts

_RAIL = "│ "

_METADATA_LINE_RE = re.compile(r"[A-Z][a-z]+: \S")
_METADATA_KEY_RE = re.compile(r"(?:^| · )(?P<key>[A-Z][a-z]+:)(?= )")
_LOCATOR_LINE_RE = re.compile(
    r"(?P<key>[A-Z][a-z]+:) (?P<locator>\S.*?#\^\S+)(?P<trail> · .*)?$"
)
# Later words may be names such as ``bob-cli`` or ``v1.2``. Dots and hyphens
# only join: a word that ends in one closes a sentence, so the line is prose.
_HEADING_RE = re.compile(r"[A-Z][a-z]+(?: \w+(?:[.-]+\w+)*){0,3}:$")
_RETIRED_HEADING_RE = re.compile(r"Retired\b")
_RETIRED_HEADING = "Retired requirements:"


@dataclass(frozen=True, slots=True)
class BeadSectionSummary:
    """One promoted task-type field, resolved ahead of rendering."""

    label: str
    lines: tuple[str, ...]
    accent_color: str
    #: Indexes of the headings in ``lines``. ``None`` leaves only their look to go by.
    headings: tuple[int, ...] | None = None


@dataclass(frozen=True, slots=True)
class BeadSectionLine:
    """One authored line; ``literal`` lines never take a hanging indent."""

    text: Text
    literal: bool = False


def resolve_bead_sections(issue: Issue) -> tuple[BeadSectionSummary, ...]:
    """Return ``issue``'s render-ready sections in spec-declared order.

    Reads the task-type registry, so TUI callers must stay inside the deferred
    detail-header enrichment worker. A broken plugin degrades to no sections
    rather than hiding the rest of the bead.
    """
    try:
        rendered = render_task_type_sections(issue)
    except Exception:
        return ()
    if not rendered:
        return ()
    accent_color = task_type_presentation(issue.task_type).accent_color
    sections = []
    for section in rendered:
        lines = _split_lines(str(section.get("value") or ""))
        shown = _shown_lines(lines, title=issue.title)
        if shown:
            headings = _heading_lines(section)
            if headings is not None:
                headings = tuple(
                    index - shown.start for index in headings if index in shown
                )
            sections.append(
                BeadSectionSummary(
                    str(section.get("label") or section.get("field") or ""),
                    tuple(lines[shown.start : shown.stop]),
                    accent_color,
                    headings,
                )
            )
    return tuple(sections)


def bead_section_lines(value: str, *, title: str) -> tuple[str, ...]:
    """Split a section value into authored lines, without a repeated title.

    Every surface already shows the title above, so an exact repeat is noise.
    A stored title that was shortened no longer matches, which keeps the full
    wording visible here.
    """
    lines = _split_lines(value)
    shown = _shown_lines(lines, title=title)
    return tuple(lines[shown.start : shown.stop])


def _split_lines(text: str) -> list[str]:
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _shown_lines(lines: Sequence[str], *, title: str) -> range:
    """Return which lines are left without blank edges and a repeated title."""
    written = [index for index, line in enumerate(lines) if line.strip()]
    if not written:
        return range(0)
    start = written[0]
    if len(written) > 1 and lines[start].strip() == title.strip():
        start = written[1]
    return range(start, written[-1] + 1)


def _heading_lines(section: Mapping[str, Any]) -> tuple[int, ...] | None:
    """Return the headings' indexes in the split value, when the parts tell."""
    parts = task_type_section_parts(section)
    if parts is None:
        return None
    raw_lines = str(section.get("value") or "").split("\n")
    return tuple(
        # Count again: splitting also breaks lines at a lone carriage return.
        len(_split_lines("\n".join(raw_lines[: part.line])))
        for part in parts
        if part.heading is not None
    )


def normalize_bead_notes(text: str | None) -> str | None:
    """Normalize persisted bead notes without flattening intentional lines."""
    if not text:
        return None
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    return normalized or None


def tinted_section_lines(
    lines: Sequence[str],
    *,
    accent_color: str,
    headings: Sequence[int] | None = None,
) -> Iterator[BeadSectionLine]:
    """Style structure quietly and leave the request itself at full contrast.

    Every line comes back verbatim: only spans are added. Metadata is styled
    in the opening block alone, so prose such as ``Note: ...`` further down
    keeps its contrast. *headings* holds the indexes of the heading lines; when
    it is ``None``, lines that look like headings count as such.
    """
    # Loaded at its use sites: only drawing needs it, and this module is on the
    # TUI's startup import path.
    from sase.hanging_text import advance_fence

    fence: str | None = None
    preamble = True
    retired = False
    after_blank = True
    for index, line in enumerate(lines):
        text = Text(line)
        if headings is not None and index in headings:
            # A known heading is never code, whatever a fence above it left open.
            retired = line == _RETIRED_HEADING
            text.stylize("bold dim" if retired else "bold")
            fence = None
            preamble = after_blank = False
            yield BeadSectionLine(text)
            continue
        base_style = "dim" if retired else ""
        fenced, fence = advance_fence(line, fence)
        if fenced:
            text.stylize(base_style)
            yield BeadSectionLine(text, literal=True)
            preamble = after_blank = False
            continue
        if headings is None and _HEADING_RE.match(line):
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
        yield BeadSectionLine(text)


def _tint_metadata(text: Text, *, accent_color: str) -> None:
    if match := _LOCATOR_LINE_RE.match(text.plain):
        text.stylize("dim", *match.span("key"))
        text.stylize(accent_color, *match.span("locator"))
        text.stylize("dim", *match.span("trail"))
        return
    for match in _METADATA_KEY_RE.finditer(text.plain):
        text.stylize("dim", *match.span("key"))


def railed_section_rows(
    lines: Iterable[BeadSectionLine],
    *,
    accent_color: str,
    console: Console,
    width: int,
) -> Iterator[Text]:
    """Wrap ``lines`` behind a continuous accent rail, ``width`` cells in all."""
    text_width = max(1, width - cell_len(_RAIL))
    for line in lines:
        for wrapped in wrap_section_line(line, console, text_width):
            row = Text(no_wrap=True)
            row.append(_RAIL, style=accent_color)
            row.append_text(wrapped)
            yield row


def wrap_section_line(
    line: BeadSectionLine, console: Console, width: int
) -> Iterator[Text]:
    """Wrap one authored line, aligning list continuations with their text."""
    from sase.hanging_text import (
        expanded_tabs,
        list_marker_length,
        wrap_hanging_text,
    )

    text = expanded_tabs(line.text)
    hang = 0 if line.literal else list_marker_length(text.plain)
    yield from wrap_hanging_text(text, console, width, hang=hang)


__all__ = [
    "BeadSectionLine",
    "BeadSectionSummary",
    "bead_section_lines",
    "normalize_bead_notes",
    "railed_section_rows",
    "resolve_bead_sections",
    "tinted_section_lines",
    "wrap_section_line",
]
