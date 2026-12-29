"""Parse a gate's notes into display blocks without rewriting a character.

Notes are plain strings. A few conventions the ``/sase_gate`` skill teaches
(labels, ``Label: value`` lines, lists, fences) give them a layout. Everything
here is a ``(start, end)`` range over the one joined text the reviewer sees, so
the copy panel, the detector, and the screen can never disagree about it.

This module draws nothing. ``gate_notes_view.py`` draws the blocks in the gate
and ``notification_modal_gate.py`` draws them in the inbox pane, each with its
own styles for the semantic roles.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from typing import Literal, NamedTuple

from .gate_copy_items import join_gate_notes
from .question_pane_cues import code_spans, fence_regions, literal_spans

BlockKind = Literal["text", "code", "item", "fact"]
NoteRole = Literal[
    "label",
    "marker",
    "strong",
    "delimiter",
    "hash",
    "code",
    "backtick",
    "fence",
    "declared",
    "found",
    "copied",
]

_LABEL_MAX_CHARS = 48
_FACT_LABEL_MAX_CHARS = 24

_ITEM_RE = re.compile(r"([-*•]|\d{1,2}[.)])( +)")
_BULLETS = frozenset("-*•")
_SENTENCE_END_RE = re.compile(r"[.!?] ")
_STRONG_RE = re.compile(r"(?<!\*)\*\*(?![\s*])([^\n]+?)(?<![\s*])\*\*(?!\*)")
_HASH_RE = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{20,}(?![0-9A-Za-z])")


class NoteRange(NamedTuple):
    """A half-open range over the joined text."""

    start: int
    end: int


class _NoteSpan(NamedTuple):
    """One styled range; a later span wins where two overlap."""

    start: int
    end: int
    role: NoteRole


@dataclass(frozen=True)
class NoteRow:
    """One row of layout: a body, with a marker or label cell before it."""

    body: NoteRange
    head: NoteRange | None = None


@dataclass(frozen=True)
class NoteBlock:
    """Consecutive rows drawn alike, with *gap* blank rows above them."""

    kind: BlockKind
    rows: tuple[NoteRow, ...]
    gap: int = 0


@dataclass(frozen=True)
class GateNotes:
    """The joined notes, their blocks in reading order, and their styles."""

    text: str
    blocks: tuple[NoteBlock, ...]
    spans: tuple[_NoteSpan, ...]

    def cells(self) -> tuple[NoteRange, ...]:
        """Return every displayed range in reading order."""
        return tuple(
            cell
            for block in self.blocks
            for row in block.rows
            for cell in (row.head, row.body)
            if cell is not None
        )

    def source(self, cell: NoteRange) -> str:
        """Return the exact authored text of one cell."""
        return self.text[cell.start : cell.end]

    def shown_spans(self, cell: NoteRange, shown: str) -> list[_NoteSpan]:
        """Return the styles of *cell* as offsets into its *shown* text.

        Textual and Rich both drop a few control characters, such as the
        ``\\r`` of a CRLF line, so *shown* can be shorter than the source.
        """
        offsets = _shown_offsets(self.source(cell), shown)
        spans: list[_NoteSpan] = []
        for start, end, role in self.spans:
            start, end = max(start, cell.start), min(end, cell.end)
            if start >= end:
                continue
            first, last = offsets[start - cell.start], offsets[end - cell.start]
            if first < last:
                spans.append(_NoteSpan(first, last, role))
        return spans


def parse_gate_notes(
    notes: Sequence[str],
    *,
    declared: Iterable[str] = (),
    found: Iterable[str] = (),
    copied: Collection[str] = (),
) -> GateNotes:
    """Lay out *notes* and mark the values the reviewer can copy.

    *declared* and *found* are the snippet and detected texts from the gate
    loader. Blocks depend only on the notes, so a new *copied* set restyles the
    same cells.
    """
    text = join_gate_notes(notes)
    _, fences = fence_regions(text)
    parser = _BlockParser(text, _split_lines(notes), dict(fences))
    parser.run()
    return GateNotes(
        text=text,
        blocks=tuple(parser.blocks),
        spans=(
            *parser.spans,
            *_inline_spans(text, fences),
            *_copy_spans(text, declared, found, copied),
        ),
    )


class _Line(NamedTuple):
    """One line of the joined text and the note it belongs to."""

    start: int
    end: int
    note: int
    note_end: int


def _split_lines(notes: Sequence[str]) -> list[_Line]:
    lines: list[_Line] = []
    start = 0
    for index, note in enumerate(notes):
        note_end = start + len(note)
        for line in note.split("\n"):
            lines.append(_Line(start, start + len(line), index, note_end))
            start += len(line) + 1
    return lines


class _BlockParser:
    """One pass over the lines, collecting blocks and their label styles."""

    def __init__(self, text: str, lines: list[_Line], fences: dict[int, int]) -> None:
        self.blocks: list[NoteBlock] = []
        self.spans: list[_NoteSpan] = []
        self._text = text
        self._lines = lines
        self._fences = fences

    def run(self) -> None:
        index = blanks = 0
        while index < len(self._lines):
            if self._is_blank(index):
                blanks += 1
                index += 1
                continue
            before = self._lines[index - 1] if index else None
            new_note = before is not None and before.note != self._lines[index].note
            gap = blanks
            if new_note and not blanks and not self._continues_bullets(index):
                gap = 1
            starts_prose = bool(blanks) or new_note or before is None
            index = self._take_block(index, gap, starts_prose)
            blanks = 0

    def _take_block(self, index: int, gap: int, starts_prose: bool) -> int:
        """Append the block that starts at line *index*; return the next line."""
        line = self._lines[index]
        if line.start in self._fences:
            return self._take_fence(index, gap)
        if (marker := self._item(index)) is not None:
            after = self._after_prose(index)
            head = NoteRange(*marker.span(1))
            body = NoteRange(marker.end(), self._lines[after - 1].end)
            self.spans.append(_NoteSpan(*head, "marker"))
            self._mark_label(body.start, line)
            self.blocks.append(NoteBlock("item", (NoteRow(body, head),), gap))
            return after
        if facts := self._facts(index):
            self.spans.extend(
                _NoteSpan(*row.head, "label") for row in facts if row.head
            )
            self.blocks.append(NoteBlock("fact", facts, gap))
            return index + len(facts)
        after = self._after_prose(index, stop_at_facts=True)
        if starts_prose:
            self._mark_label(line.start, line)
        body = NoteRange(line.start, self._lines[after - 1].end)
        self.blocks.append(NoteBlock("text", (NoteRow(body),), gap))
        return after

    def _take_fence(self, index: int, gap: int) -> int:
        """Append one whole closed fence, even when it spans several notes."""
        start = self._lines[index].start
        after = index
        while (
            after < len(self._lines) and self._lines[after].start < self._fences[start]
        ):
            after += 1
        body = NoteRange(start, self._lines[after - 1].end)
        self.blocks.append(NoteBlock("code", (NoteRow(body),), gap))
        return after

    def _after_prose(self, index: int, *, stop_at_facts: bool = False) -> int:
        """Return the line after the paragraph or list item that starts here."""
        after = index + 1
        while (
            after < len(self._lines)
            and self._lines[after].note == self._lines[index].note
            and not self._is_blank(after)
            and self._lines[after].start not in self._fences
            and self._item(after) is None
            and not (stop_at_facts and self._facts(after, limit=2))
        ):
            after += 1
        return after

    def _facts(self, index: int, *, limit: int | None = None) -> tuple[NoteRow, ...]:
        """Return the run of two or more ``Label: value`` lines at *index*."""
        rows: list[NoteRow] = []
        note = self._lines[index].note
        for line in self._lines[index : None if limit is None else index + limit]:
            row = self._fact(line) if line.note == note else None
            if row is None:
                break
            rows.append(row)
        return tuple(rows) if len(rows) > 1 else ()

    def _fact(self, line: _Line) -> NoteRow | None:
        if line.start in self._fences or _ITEM_RE.match(
            self._text, line.start, line.end
        ):
            return None
        colon = self._label_colon(line.start, line.end, _FACT_LABEL_MAX_CHARS)
        if colon is None:
            return None
        rest = self._text[colon + 1 : line.end]
        value = rest.lstrip()
        if not value:
            return None
        value_start = line.end - len(value)
        return NoteRow(
            NoteRange(value_start, line.end), NoteRange(line.start, colon + 1)
        )

    def _mark_label(self, start: int, line: _Line) -> None:
        """Style the label that opens prose at *start*, if one does."""
        colon = self._label_colon(start, line.end, _LABEL_MAX_CHARS)
        if colon is None:
            return
        # A label that ends its line introduces whatever its note says next.
        if not self._text[colon + 1 : line.note_end].strip():
            return
        self.spans.append(_NoteSpan(start, colon + 1, "label"))

    def _label_colon(self, start: int, end: int, max_chars: int) -> int | None:
        """Return the offset of the colon that closes a valid label.

        Only the first colon counts and whitespace has to follow it, which
        rules out URL schemes and clock times such as ``22:34 EST``.
        """
        colon = self._text.find(":", start, end)
        if colon < 0:
            return None
        following = self._text[colon + 1 : end]
        if following.strip() and not following.startswith(" "):
            return None
        label = self._text[start:colon]
        if (
            not label.strip()
            or len(label) > max_chars
            or "`" in label
            or _SENTENCE_END_RE.search(label)
            or not _balanced(label)
        ):
            return None
        return colon

    def _continues_bullets(self, index: int) -> bool:
        """Return whether bullets on both sides of a note boundary touch."""
        marker = self._item(index)
        if marker is None or marker.group(1) not in _BULLETS or not self.blocks:
            return False
        last = self.blocks[-1]
        head = last.rows[-1].head
        return (
            last.kind == "item"
            and head is not None
            and self._text[head.start : head.end] in _BULLETS
        )

    def _item(self, index: int) -> re.Match[str] | None:
        line = self._lines[index]
        return _ITEM_RE.match(self._text, line.start, line.end)

    def _is_blank(self, index: int) -> bool:
        line = self._lines[index]
        return not self._text[line.start : line.end].strip()


def _balanced(text: str) -> bool:
    """Return whether every parenthesis in *text* closes in order."""
    depth = 0
    for char in text:
        depth += (char == "(") - (char == ")")
        if depth < 0:
            return False
    return depth == 0


def _inline_spans(
    text: str, fences: tuple[tuple[int, int], ...]
) -> Iterable[_NoteSpan]:
    """Yield emphasis, long hashes, then code, so that code always wins."""
    code = code_spans(text)
    # Hide code from the prose patterns without moving any other character.
    prose = list(text)
    for start, end in (*fences, *((start, end) for start, end, _ in code)):
        prose[start:end] = "\0" * (end - start)
    visible = "".join(prose)
    for match in _STRONG_RE.finditer(visible):
        start, end = match.span()
        yield _NoteSpan(start + 2, end - 2, "strong")
        yield _NoteSpan(start, start + 2, "delimiter")
        yield _NoteSpan(end - 2, end, "delimiter")
    for match in _HASH_RE.finditer(visible):
        yield _NoteSpan(*match.span(), "hash")
    for start, end, role in code:
        yield _NoteSpan(start, end, role)


def _copy_spans(
    text: str, declared: Iterable[str], found: Iterable[str], copied: Collection[str]
) -> Iterable[_NoteSpan]:
    """Yield the copyable values, placing declared ones before found ones."""
    covered = bytearray(len(text))
    ranked: tuple[tuple[NoteRole, Iterable[str]], ...] = (
        ("declared", declared),
        ("found", found),
    )
    for role, values in ranked:
        for start, end, value in literal_spans(
            text, values, covered=covered, whole_words=True
        ):
            yield _NoteSpan(start, end, "copied" if value in copied else role)


def _shown_offsets(source: str, shown: str) -> Sequence[int]:
    """Map each source offset to its offset once the display filtered it."""
    if len(source) == len(shown):
        return range(len(source) + 1)
    offsets = [0]
    for char in source:
        at = offsets[-1]
        offsets.append(at + (at < len(shown) and shown[at] == char))
    return offsets


__all__ = [
    "GateNotes",
    "NoteBlock",
    "NoteRange",
    "NoteRole",
    "NoteRow",
    "parse_gate_notes",
]
