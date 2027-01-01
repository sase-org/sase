"""Railed, quietly tinted values for promoted BEAD-lane sections."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace

from rich.console import Console, ConsoleOptions, RenderResult
from rich.text import Text

from sase.bead.section_presentation import (
    BeadSectionLine,
    railed_section_rows,
    tinted_section_lines,
)

from ...models.agent_associated_plan import BeadSectionSummary
from ._agent_context_common import more_lines_text

BEAD_SECTION_DIGEST_LINES = 12


@dataclass(frozen=True, slots=True)
class BeadSectionValue:
    """One section value that re-wraps behind a continuous accent rail."""

    section: BeadSectionSummary
    digest: bool
    attachment_hints: Mapping[str, int] = field(default_factory=dict)

    @property
    def logical_text(self) -> Text:
        """Return the authored lines without the rail, for text consumers."""
        text = Text("\n").join(line.text for line in self._visible_lines())
        if hidden := self._hidden_line_count():
            text.append("\n")
            text.append_text(more_lines_text(hidden))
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
            yield more_lines_text(hidden)

    def _hidden_line_count(self) -> int:
        if not self.digest:
            return 0
        return max(0, len(self.section.lines) - BEAD_SECTION_DIGEST_LINES)

    def shown_source_lines(self) -> tuple[str, ...]:
        """Return the authored lines this detail level shows."""
        lines = self.section.lines
        return lines[:BEAD_SECTION_DIGEST_LINES] if self.digest else lines

    def _visible_lines(self) -> tuple[BeadSectionLine, ...]:
        lines = tuple(
            tinted_section_lines(
                self.shown_source_lines(),
                accent_color=self.section.accent_color,
                headings=self.section.headings,
            )
        )
        if not self.attachment_hints:
            return lines
        from ._agent_bead_attachments import mark_attachment_names

        # Markers go in after the tint, which reads the authored line, and before
        # the wrap, which has to measure them.
        return tuple(
            replace(line, text=mark_attachment_names(line.text, self.attachment_hints))
            for line in lines
        )


def bead_section_is_foldable(section: BeadSectionSummary) -> bool:
    """Return whether the resting fold level hides part of ``section``."""
    return len(section.lines) > BEAD_SECTION_DIGEST_LINES
