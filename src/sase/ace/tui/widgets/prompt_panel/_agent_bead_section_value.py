"""Railed, quietly tinted values for promoted BEAD-lane sections."""

from __future__ import annotations

from dataclasses import dataclass

from rich.console import Console, ConsoleOptions, RenderResult
from rich.text import Text

from sase.bead.section_presentation import (
    BeadSectionLine,
    railed_section_rows,
    tinted_section_lines,
)

from ...models.agent_associated_plan import BeadSectionSummary
from ._agent_context_common import COLOR_TRUNCATION, count_phrase

BEAD_FOLD_HINT = "zz to show"
BEAD_SECTION_DIGEST_LINES = 12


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
        yield from railed_section_rows(
            self._visible_lines(),
            accent_color=self.section.accent_color,
            console=console,
            width=options.max_width,
        )
        if hidden := self._hidden_line_count():
            yield _more_lines_text(hidden)

    def _hidden_line_count(self) -> int:
        if not self.digest:
            return 0
        return max(0, len(self.section.lines) - BEAD_SECTION_DIGEST_LINES)

    def _visible_lines(self) -> tuple[BeadSectionLine, ...]:
        lines = self.section.lines
        if self.digest:
            lines = lines[:BEAD_SECTION_DIGEST_LINES]
        return tuple(
            tinted_section_lines(
                lines,
                accent_color=self.section.accent_color,
                headings=self.section.headings,
            )
        )


def bead_section_is_foldable(section: BeadSectionSummary) -> bool:
    """Return whether the resting fold level hides part of ``section``."""
    return len(section.lines) > BEAD_SECTION_DIGEST_LINES


def _more_lines_text(hidden: int) -> Text:
    return Text(
        f"+{count_phrase(hidden, 'more line')} ({BEAD_FOLD_HINT})",
        style=COLOR_TRUNCATION,
    )
