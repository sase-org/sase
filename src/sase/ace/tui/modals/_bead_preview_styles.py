"""Shared colors and status glyphs for the bead preview card."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sase.bead.model import Issue, Status
from sase.bead_flag_presentation import FLAG_ACCENT
from sase.bead_status_presentation import bead_status_presentation
from sase.bead_type_presentation import BEAD_TYPE_PRESENTATIONS
from sase.macro.highlight_theme import derive_argument_color
from sase.phase_size_presentation import PHASE_SIZE_ACCENTS

COLOR_MUTED = "dim"
COLOR_LABEL = "dim"


@dataclass(frozen=True)
class BeadCardPalette:
    """Contrast-adapted colors for the bead preview card."""

    plan: str
    phase: str
    task: str
    flag: str
    statuses: dict[str, str]
    sizes: dict[str, str]

    def type_color(self, key: str) -> str:
        """Return the adapted accent for a type key."""
        return {
            "plan": self.plan,
            "phase": self.phase,
            "task": self.task,
            "flag": self.flag,
        }[key]


def bead_card_palette(theme: Any) -> BeadCardPalette:
    """Return contrast-adapted type, status, and size colors."""
    background = getattr(theme, "background", None) or "#000000"
    foreground = getattr(theme, "foreground", None)

    def adapt(color: str) -> str:
        return (
            derive_argument_color(
                color,
                foreground=foreground,
                background=background,
            )
            or color
        )

    statuses = {
        name: adapt(presentation.rich_color)
        for name, presentation in (
            (status, bead_status_presentation(status))
            for status in (
                "open",
                "claimed",
                "ready",
                "snoozed",
                "in_progress",
                "closed",
            )
        )
    }
    sizes: dict[str, str] = {
        name: adapt(accent) for name, accent in PHASE_SIZE_ACCENTS.items()
    }
    return BeadCardPalette(
        plan=adapt(BEAD_TYPE_PRESENTATIONS["plan"].accent_color),
        phase=adapt(BEAD_TYPE_PRESENTATIONS["phase"].accent_color),
        task=adapt(BEAD_TYPE_PRESENTATIONS["task"].accent_color),
        flag=adapt(FLAG_ACCENT),
        statuses=statuses,
        sizes=sizes,
    )


def status_glyph(issue: Issue, palette: BeadCardPalette) -> tuple[str, str]:
    try:
        presentation = bead_status_presentation(issue.status)
    except ValueError:
        return "?", COLOR_MUTED
    status_key = _status_value(issue.status)
    color = palette.statuses.get(status_key, presentation.rich_color)
    return presentation.tui_glyph, color


def _status_value(status: Status | str) -> str:
    return status.value if isinstance(status, Status) else str(status)


def is_closed(issue: Issue) -> bool:
    return _status_value(issue.status) == Status.CLOSED.value
