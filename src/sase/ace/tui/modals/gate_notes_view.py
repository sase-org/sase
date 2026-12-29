"""Draw a gate's parsed notes as spaced, aligned, wrapping rows.

Every cell shows an exact slice of the notes. Blank rows, hanging indents, and
aligned columns are margins and widths, so they never reach a selection.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator, Sequence
from typing import Any

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.events import Resize
from textual.selection import Selection
from textual.widget import Widget
from textual.widgets import Static

from .gate_notes import (
    GateNotes,
    NoteBlock,
    NoteRange,
    NoteRole,
    NoteRow,
    parse_gate_notes,
)
from .question_pane_cues import (
    CODE_STYLES,
    COPIED_CHIP_STYLE,
    TEAL,
    UNCOPIED_CHIP_STYLE,
)

_LABEL_STYLE = "bold $text-accent"
_ROLE_STYLES: dict[NoteRole, str] = {
    "label": _LABEL_STYLE,
    "marker": _LABEL_STYLE,
    "strong": "bold",
    "delimiter": "$foreground-disabled",
    "hash": "$foreground-muted",
    "code": CODE_STYLES["code"],
    "backtick": CODE_STYLES["backtick"],
    "fence": CODE_STYLES["fence"],
    "declared": UNCOPIED_CHIP_STYLE,
    # Teal text is unreadable on a light surface, so only the well is teal.
    "found": f"underline $text on {TEAL} 10%",
    "copied": COPIED_CHIP_STYLE,
}

_STACK_BELOW_CELLS = 60


class _NoteCell(Static):
    """One slice of the notes that copies back exactly as it was written."""

    def __init__(self, notes: GateNotes, cell: NoteRange, separator: str) -> None:
        content = _cell_content(notes, cell)
        super().__init__(content, markup=False)
        self._cell = cell
        self._separator = separator
        self._shown_spans = content.spans

    def restyle(self, notes: GateNotes) -> None:
        """Repaint in place when copying changed this cell's styles."""
        content = _cell_content(notes, self._cell)
        if content.spans != self._shown_spans:
            self._shown_spans = content.spans
            self.update(content, layout=False)

    def get_selection(self, selection: Selection) -> tuple[str, str] | None:
        """Join a full cell to the next one with their authored separator."""
        selected = super().get_selection(selection)
        if selected is None or selection.end is not None:
            return selected
        return selected[0], self._separator


class GateNotesView(Vertical):
    """The Context notes of one gate."""

    def __init__(
        self,
        notes: Sequence[str],
        *,
        declared: Sequence[str] = (),
        found: Sequence[str] = (),
        copied: Collection[str] = (),
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._source = tuple(notes)
        self._declared = tuple(declared)
        self._found = tuple(found)
        self._notes = self._parse(copied)

    def compose(self) -> ComposeResult:
        if not self._notes.blocks:
            yield Static("No notes were provided.", classes="gate-notes-empty")
            return
        separators = _separators(self._notes)
        for block in self._notes.blocks:
            head_width = max(map(self._head_width, block.rows))
            for index, row in enumerate(block.rows):
                widget = self._row_widget(block, row, head_width, separators)
                widget.styles.margin = (0 if index else block.gap, 0, 0, 0)
                yield widget

    def on_resize(self, _event: Resize) -> None:
        """Give narrow fact values the full width below their labels."""
        self.set_class(self.size.width < _STACK_BELOW_CELLS, "-stacked")

    def set_copied(self, copied: Collection[str]) -> None:
        """Restyle the copyable values without remounting a cell."""
        self._notes = self._parse(copied)
        for cell in self.query(_NoteCell):
            cell.restyle(self._notes)

    def _parse(self, copied: Collection[str]) -> GateNotes:
        return parse_gate_notes(
            self._source, declared=self._declared, found=self._found, copied=copied
        )

    def _head_width(self, row: NoteRow) -> int:
        if row.head is None:
            return 0
        return _cell_content(self._notes, row.head).cell_length

    def _row_widget(
        self,
        block: NoteBlock,
        row: NoteRow,
        head_width: int,
        separators: Iterator[str],
    ) -> Widget:
        if row.head is None:
            cell = _NoteCell(self._notes, row.body, next(separators))
            cell.add_class(f"gate-notes-{block.kind}")
            return cell
        head = _NoteCell(self._notes, row.head, next(separators))
        head.add_class("gate-notes-head")
        # The extra cell is the gutter between the two columns.
        head.styles.width = head_width + 1
        body = _NoteCell(self._notes, row.body, next(separators))
        body.add_class("gate-notes-body")
        return Horizontal(head, body, classes=f"gate-notes-row gate-notes-{block.kind}")


def _cell_content(notes: GateNotes, cell: NoteRange) -> Content:
    """Return one cell as literal, styled text."""
    content = Content(notes.source(cell))
    for start, end, role in notes.shown_spans(cell, content.plain):
        content = content.stylize(_ROLE_STYLES[role], start, end)
    return content


def _separators(notes: GateNotes) -> Iterator[str]:
    """Yield the authored text between each cell and the next one.

    ``Content`` filters it like the cells, so a CRLF gap copies as plain rows.
    """
    cells = notes.cells()
    for cell, following in zip(cells, cells[1:], strict=False):
        yield Content(notes.text[cell.end : following.start]).plain
    yield "\n"


__all__ = ["GateNotesView"]
