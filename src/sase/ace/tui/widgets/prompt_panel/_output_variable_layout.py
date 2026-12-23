"""Readable, width-aware layout for one SASE variable.

The stored value is never reflowed. A :class:`VariableBlock` is built once from
the raw value and wraps its rows each time Rich renders it, so the same block
follows panel splits, zoom, and terminal resizes.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, RenderResult
from rich.segment import Segment
from rich.text import Span, Text

from sase.core.output_variable_display import format_var_key, format_var_value_lines
from sase.core.output_variable_values import VarValue
from sase.hanging_text import (
    advance_fence,
    expanded_tabs,
    fold_text_by_cells,
    list_marker_length,
    wrap_hanging_text,
)
from sase.macro._inline_code import inline_code_spans

from ._agent_context_common import COLOR_REASON, count_phrase
from ._helpers import PROMPT_PANEL_LINE_CELL_LIMIT
from ._hint_caps import HINT_TRUNCATION_MESSAGE, HINT_TRUNCATION_STYLE
from ._output_variable_rich import var_value_style

_NAME_STYLE = "bold #87D7FF"
_NESTED_KEY_STYLE = "#87D7FF"
_PROSE_STYLE = COLOR_REASON
_INLINE_CODE_STYLE = "#87D7D7"
_BULLET_STYLE = "#5FAFD7"
_COUNT_STYLE = "dim"

_BULLET = "• "
_BULLET_CELLS = 2
_SPACE = Text(" ")
_NEWLINE = Text("\n")
_NESTED_INDENT = 2
# Indentation gives way before the text column gets narrower than this.
_MIN_TEXT_CELLS = 24
# One double-width character: below this a marker takes a row of its own.
_MIN_BODY_CELLS = 2

# Adds file hints to one piece, or returns ``None`` when it is over budget.
type HintAnnotator = Callable[[Text], Text | None]
# The logical ``(start, end)`` header range that one block draws.
type VariableBlockRange = tuple[int, int, VariableBlock]


@dataclass(frozen=True, slots=True)
class _Row:
    """One authored row: an optional bullet and key, then its value.

    ``column`` is where the text starts, past the bullet but not counting the
    block's gutter. Prose wraps at words; everything else folds by cells.
    """

    column: int
    bullet: bool = False
    head: Text | None = None
    value: Text | None = None
    prose: bool = False
    hang: int = 0
    # Joined once here: every measure and paint may need it.
    beside: Text = field(init=False)

    def __post_init__(self) -> None:
        if self.head is None or self.value is None:
            beside = self.head or self.value or Text()
        else:
            beside = _joined((self.head, _SPACE, self.value))
        object.__setattr__(self, "beside", beside)


@dataclass(frozen=True, slots=True)
class VariableBlock:
    """One variable whose rows are placed when Rich supplies a width."""

    rows: tuple[_Row, ...]
    gutter: int
    label: Text | None
    logical_text: Text

    def __rich_console__(
        self,
        console: Console,
        options: ConsoleOptions,
    ) -> RenderResult:
        width = max(1, options.max_width)
        label = self.label
        for row in self.rows:
            yield from self._render_row(row, console, width, label)
            label = None

    def _render_row(
        self,
        row: _Row,
        console: Console,
        width: int,
        label: Text | None,
    ) -> Iterator[Segment]:
        prose_width = min(width, PROMPT_PANEL_LINE_CELL_LIMIT)
        value_width = prose_width if row.prose else width
        natural = self.gutter + row.column
        widest_indent = max(0, prose_width - _MIN_TEXT_CELLS)
        markers = (self.gutter if label is not None else 0) + (
            _BULLET_CELLS if row.bullet else 0
        )
        column = max(markers, min(natural, widest_indent))
        lead = _lead_text(label, column=column, bullet=row.bullet)
        if width - column < _MIN_BODY_CELLS:
            for line in fold_text_by_cells(lead, width):
                yield from line.render(console, end="\n")
            lead, column = Text(), 0

        value = row.value
        lines: Iterable[Text]
        if row.head is None:
            lines = _value_lines(row, console, value_width - column)
            value = None
        elif value is None:
            lines = fold_text_by_cells(row.head, width - column)
        elif column + row.beside.cell_len <= value_width:
            lines = (row.beside,)
            value = None
        else:
            lines = fold_text_by_cells(row.head, width - column)
        yield from _render_lines(lines, console, lead=lead, column=column)
        if value is None:
            return
        below = min(natural + _NESTED_INDENT, widest_indent)
        spare = width - value.cell_len
        if not row.prose and 0 <= spare < below:
            # A path or ref that fits the panel moves left instead of folding.
            below = min(_NESTED_INDENT, spare)
        yield from _render_lines(
            _value_lines(row, console, value_width - below),
            console,
            lead=Text(" " * below),
            column=below,
        )


def build_variable_block(
    value: VarValue,
    *,
    name: str | None = None,
    label: Text | None = None,
    indent: int = 0,
    quote_literals: bool = True,
    annotate: HintAnnotator | None = None,
) -> VariableBlock:
    """Build the rows for one variable from its raw ``value``.

    ``label`` marks the first row and reserves its width as a gutter; ``indent``
    is a blank gutter. ``name`` is shown as given and never gets file hints.
    ``quote_literals=False`` shows strings that were already display text.
    """
    builder = _RowBuilder(quote_literals=quote_literals, annotate=annotate)
    key = None
    if name is not None:
        shown_name = format_var_key(name) if "\n" in name else name
        key = expanded_tabs(_plain_text(shown_name, _NAME_STYLE))
    builder.add(value, column=0, key=key)
    if builder.over_budget:
        builder.rows.append(
            _Row(
                column=_NESTED_INDENT,
                value=_plain_text(
                    f"… {HINT_TRUNCATION_MESSAGE}", HINT_TRUNCATION_STYLE
                ),
                prose=True,
            )
        )
    gutter = cell_len(label.plain) if label is not None else indent
    rows = tuple(builder.rows)
    return VariableBlock(
        rows=rows,
        gutter=gutter,
        label=label,
        logical_text=_logical_text(rows, gutter=gutter, label=label),
    )


def append_variable_block(
    text: Text,
    block: VariableBlock,
    ranges: list[VariableBlockRange],
) -> None:
    """Append a block's logical text and record the range it draws."""
    start = len(text)
    text.append_text(block.logical_text)
    ranges.append((start, len(text), block))


class _RowBuilder:
    """Flatten one value into rows, adding file hints in display order."""

    def __init__(
        self,
        *,
        quote_literals: bool,
        annotate: HintAnnotator | None,
    ) -> None:
        self.rows: list[_Row] = []
        self.over_budget = False
        self._quote_literals = quote_literals
        self._annotate = annotate

    def add(
        self,
        value: VarValue,
        *,
        column: int,
        key: Text | None = None,
        bullet: bool = False,
    ) -> None:
        if isinstance(value, list) and value:
            self._add_list(value, column=column, key=key, bullet=bullet)
        elif isinstance(value, dict) and value:
            self._add_map(value, column=column, key=key, bullet=bullet)
        elif isinstance(value, str) and "\n" in value:
            self._add_lines(value, column=column, key=key, bullet=bullet)
        else:
            prose = isinstance(value, str) and _is_prose(value)
            self.rows.append(
                _Row(
                    column=column,
                    bullet=bullet,
                    head=_key_head(key) if key is not None else None,
                    value=self._leaf_text(value, prose=prose),
                    prose=prose,
                )
            )

    def _add_list(
        self,
        value: list[VarValue],
        *,
        column: int,
        key: Text | None,
        bullet: bool,
    ) -> None:
        count = count_phrase(len(value), "item")
        head: Text | None = None
        if key is not None:
            head = _joined((key, _plain_text(f" · {count}", _COUNT_STYLE)))
        elif bullet:
            head = _plain_text(count, _COUNT_STYLE)
        if head is not None:
            self.rows.append(_Row(column=column, bullet=bullet, head=head))
            column += _NESTED_INDENT
        for item in value:
            self.add(item, column=column + _BULLET_CELLS, bullet=True)

    def _add_map(
        self,
        value: dict[str, VarValue],
        *,
        column: int,
        key: Text | None,
        bullet: bool,
    ) -> None:
        if key is not None:
            self.rows.append(_Row(column=column, bullet=bullet, head=_key_head(key)))
            column += _NESTED_INDENT
            bullet = False
        for item_key in sorted(value):
            shown_key = expanded_tabs(
                _plain_text(format_var_key(item_key), _NESTED_KEY_STYLE)
            )
            self.add(
                value[item_key],
                column=column,
                key=self._hinted(shown_key),
                bullet=bullet,
            )
            bullet = False

    def _add_lines(
        self,
        value: str,
        *,
        column: int,
        key: Text | None,
        bullet: bool,
    ) -> None:
        """Add a multi-line string beneath its key, one row per authored line."""
        if key is not None:
            self.rows.append(_Row(column=column, bullet=bullet, head=_key_head(key)))
            column += _NESTED_INDENT
            bullet = False
        text = expanded_tabs(Text(value))
        prose = _is_prose(value)
        # Shapes come from the raw lines, before hint labels move the text.
        shapes: list[tuple[bool, int]] = []
        fence: str | None = None
        offset = 0
        for line in text.plain.split("\n"):
            fenced, fence = advance_fence(line, fence)
            wraps = prose and not fenced
            shapes.append((wraps, list_marker_length(line) if wraps else 0))
            _stylize_string(text, line, offset, prose=wraps)
            offset += len(line) + 1
        lines = self._hinted(text).split("\n", allow_blank=True)
        for line_text, (wraps, hang) in zip(lines, shapes, strict=True):
            self.rows.append(
                _Row(
                    column=column,
                    bullet=bullet,
                    value=line_text,
                    prose=wraps,
                    hang=hang,
                )
            )
            bullet = False

    def _leaf_text(self, value: VarValue, *, prose: bool) -> Text:
        if isinstance(value, str) and (prose or not self._quote_literals):
            text = expanded_tabs(Text(value))
            _stylize_string(text, text.plain, 0, prose=prose)
            return self._hinted(text)
        (line,), _truncated = format_var_value_lines(value)
        text = _plain_text(line.text or "", var_value_style(value))
        return self._hinted(text) if isinstance(value, str) else text

    def _hinted(self, text: Text) -> Text:
        if self._annotate is None:
            return text
        annotated = self._annotate(text)
        if annotated is None:
            self.over_budget = True
            return text
        return annotated


def _is_prose(value: str) -> bool:
    """Return whether whitespace separates two non-space characters."""
    return len(value.split(None, 1)) > 1


def _plain_text(value: str, style: str) -> Text:
    text = Text(value)
    text.stylize(style)
    return text


def _key_head(key: Text) -> Text:
    """Return ``key`` with a colon in the key's own style.

    That style is the last span, after any that hint labels added.
    """
    spans = list(key.spans)
    if spans:
        start, end, style = spans[-1]
        spans[-1] = Span(start, end + 1, style)
    return Text(f"{key.plain}:", spans=spans)


def _joined(parts: Iterable[Text]) -> Text:
    """Concatenate styled parts in one pass."""
    plain: list[str] = []
    spans: list[Span] = []
    offset = 0
    for part in parts:
        spans.extend(
            Span(start + offset, end + offset, style)
            for start, end, style in part.spans
        )
        plain.append(part.plain)
        offset += len(plain[-1])
    return Text("".join(plain), spans=spans)


def _stylize_string(text: Text, line: str, offset: int, *, prose: bool) -> None:
    """Color one line of string text that starts at ``offset`` in ``text``."""
    end = offset + len(line)
    if not prose:
        text.stylize(var_value_style(line), offset, end)
        return
    text.stylize(_PROSE_STYLE, offset, end)
    for code_start, code_end in inline_code_spans(line):
        code = line[code_start:code_end]
        ticks = len(code) - len(code.lstrip("`"))
        start, stop = offset + code_start, offset + code_end
        text.stylize(_INLINE_CODE_STYLE, start, stop)
        text.stylize("dim", start, start + ticks)
        text.stylize("dim", stop - ticks, stop)


def _logical_text(
    rows: Iterable[_Row],
    *,
    gutter: int,
    label: Text | None,
) -> Text:
    """Return the styled rows unwrapped, one line each."""
    parts: list[Text] = []
    for row in rows:
        if row.beside or row.bullet or label is not None:
            column = gutter + row.column
            if column:
                parts.append(_lead_text(label, column=column, bullet=row.bullet))
            parts.append(row.beside)
        parts.append(_NEWLINE)
        label = None
    return _joined(parts)


def _lead_text(label: Text | None, *, column: int, bullet: bool) -> Text:
    """Return the ``column`` cells of label, indentation, and bullet."""
    if label is None:
        if not bullet:
            return Text(" " * column)
        return Text(
            " " * (column - _BULLET_CELLS) + _BULLET,
            spans=[Span(column - _BULLET_CELLS, column, _BULLET_STYLE)],
        )
    marker_cells = _BULLET_CELLS if bullet else 0
    lead = label.copy()
    lead.append(" " * (column - cell_len(lead.plain) - marker_cells))
    if bullet:
        lead.append(_BULLET, style=_BULLET_STYLE)
    return lead


def _value_lines(row: _Row, console: Console, width: int) -> Iterable[Text]:
    text = row.value or Text()
    if not row.prose:
        return fold_text_by_cells(text, width)
    return wrap_hanging_text(
        text,
        console,
        width,
        hang=row.hang,
        min_hanging_cells=_MIN_TEXT_CELLS,
    )


def _render_lines(
    lines: Iterable[Text],
    console: Console,
    *,
    lead: Text,
    column: int,
) -> Iterator[Segment]:
    """Render lines after ``lead``, then under their own first character."""
    for index, line in enumerate(lines):
        if index:
            yield Segment(" " * column)
        elif column:
            yield from lead.render(console)
        yield from line.render(console, end="\n")


__all__ = [
    "HintAnnotator",
    "VariableBlock",
    "VariableBlockRange",
    "append_variable_block",
    "build_variable_block",
]
