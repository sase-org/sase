"""A one-row checkbox whose box is empty until it is ticked."""

from __future__ import annotations

from typing import Any

from textual.content import Content
from textual.widgets import Checkbox


class BoxCheckbox(Checkbox):
    """A checkbox that reads right without color.

    Textual's own shows an ``X`` in both states.
    """

    def __init__(self, label: str = "", **kwargs: Any) -> None:
        super().__init__(label, compact=True, **kwargs)

    def label_text(self, width: int) -> str:
        """Return the label for a row that has *width* cells left for it."""
        del width
        return self.label.plain

    def render(self) -> Content:
        box = "[✓] " if self.value else "[ ] "
        label = Content(self.label_text(self.content_size.width - len(box)))
        style = self.get_visual_style("toggle--label")
        return Content.assemble(box, label.stylize_before(style))


__all__ = ["BoxCheckbox"]
