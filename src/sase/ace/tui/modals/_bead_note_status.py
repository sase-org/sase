"""The two rows of the Add note dialog that say what adding the note will do."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from rich.cells import cell_len
from textual.content import Content
from textual.widget import Widget
from textual.widgets import Checkbox

from ..widgets._agent_list_render_rail_names import rail_middle_elide

if TYPE_CHECKING:
    from sase.bead.changes.interrupt import InterruptChoice
    from sase.bead.changes.outlook import AgentState, NoteOutlook

_STATE_GLYPHS: dict[AgentState, str] = {
    "working": "▶",
    "monitoring": "◷",
    "asking": "?",
    "starting": "◐",
    "finished": "○",
    "elsewhere": "↻",
    "none": "○",
}
_STOP_GLYPH = "■"


def _fit(text: str, name: str, width: int) -> str:
    """Return *text* in *width* cells by shortening the *name* in it.

    The end of the sentence says what happens, so it is never what goes.
    """
    excess = cell_len(text) - width
    if excess <= 0 or not name:
        return text
    before, _, after = text.partition(name)
    return f"{before}{rail_middle_elide(name, max(1, cell_len(name) - excess))}{after}"


class NoteOutlookLine(Widget):
    """Who sees the note and when, or which agent a stop would restart."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._text = ""
        self._agent = ""

    @property
    def text(self) -> str:
        """The whole line, however little of it fits."""
        return self._text

    def show_outlook(self, outlook: NoteOutlook | None) -> None:
        """Show *outlook*, or nothing when SASE cannot tell."""
        if outlook is None:
            self._show("", "")
        else:
            self._show(f"{_STATE_GLYPHS[outlook.state]} {outlook.line}", outlook.agent)

    def show_stop(self, choice: InterruptChoice) -> None:
        """Say what stopping the monitor of *choice* does."""
        agent = choice.agent or "its agent"
        self._show(
            f"{_STOP_GLYPH} Stops the monitor and restarts {agent}.", choice.agent
        )

    def _show(self, text: str, agent: str) -> None:
        self._text, self._agent = text, agent
        self.refresh()

    def render(self) -> Content:
        # Content, not markup: a name may hold brackets.
        return Content(_fit(self._text, self._agent, self.content_size.width))


class StopMonitorCheckbox(Checkbox):
    """The choice to stop a monitor, whose box is empty until it is ticked."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(compact=True, **kwargs)
        self._command = ""

    def offer(self, choice: InterruptChoice) -> None:
        """Name the monitor that ticking the box would stop."""
        self._command = choice.command
        # Content, not markup: the command may hold brackets.
        self.label = Content(choice.text)

    def render(self) -> Content:
        box = "[✓] " if self.value else "[ ] "
        width = self.content_size.width - len(box)
        label = Content(_fit(self.label.plain, self._command, width))
        style = self.get_visual_style("toggle--label")
        return Content.assemble(box, label.stylize_before(style))


__all__ = ["NoteOutlookLine", "StopMonitorCheckbox"]
