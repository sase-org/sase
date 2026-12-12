"""Pure deck-picker model: no I/O, no Textual imports."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING

from sase.ace.tui.util.pane_grid import focus_pane, free_pane_id, other_target
from sase.ace.tui.util.pane_grid import position_glyph as _position_glyph
from sase.ace.tui.util.pane_grid import position_name as _position_name

from .layout import is_zoomed
from .model import DeckAreaState, DeckId, DeckLayout, cycle_deck_id
from .spec import active_deck_cycle
from .titles import (
    DECK_BLURBS,
    DECK_COUNT_NOUNS,
    DECK_GLYPHS,
    DECK_NAMES,
    DECK_PICKER_KEYS,
)

_BACK_KEY_RESERVED = frozenset({"j", "k", "q", "enter", "escape"})

if TYPE_CHECKING:
    from .availability import DeckAvailability


def panel_position_label(state: DeckAreaState, pane_id: int) -> str:
    """Return the position label for ``pane_id``."""
    if is_zoomed(state):
        return "zoomed"
    if state.layout is DeckLayout.SINGLE:
        return "deck"
    return _position_name(state.grid, pane_id)


@dataclass(frozen=True)
class _OtherPanelTarget:
    """Where a capital deck letter sends the picked deck."""

    panel_index: int
    label: str
    opens_split: bool
    ends_zoom: bool
    glyph: str = ""


def other_panel_target(state: DeckAreaState, source_index: int) -> _OtherPanelTarget:
    """Resolve the "other panel" for a picker opened from ``source_index``.

    A single (or zoomed-from-single) deck area opens a new bottom panel. Any
    split, including one hidden behind a zoom, keeps its layout and targets
    the most recently focused other pane, falling back to the next pane in
    reading order. An unknown source resolves from the focused pane.
    """
    base = state.zoom_snapshot if state.zoom_snapshot is not None else state
    ends_zoom = is_zoomed(state)
    if base.layout is DeckLayout.SINGLE:
        new_id = free_pane_id(base.grid)
        if new_id is None:
            new_id = 1
        return _OtherPanelTarget(
            panel_index=new_id, label="bottom", opens_split=True, ends_zoom=ends_zoom
        )
    source = source_index if source_index in base.grid.panes else base.grid.focused
    target = other_target(focus_pane(base.grid, source))
    if target is None:
        target = source
    try:
        glyph = _position_glyph(base.grid, target)
    except Exception:
        glyph = ""
    return _OtherPanelTarget(
        panel_index=target,
        label=panel_position_label(base, target),
        opens_split=False,
        ends_zoom=ends_zoom,
        glyph=glyph,
    )


def deck_picker_other_hint(target: _OtherPanelTarget) -> str:
    """Return the phrase telling where a capital deck letter goes.

    With three panels the hint names the MRU target with its position
    glyph, for example "show in the ◲ bottom-right panel".
    """
    if target.opens_split:
        phrase = "open in a new bottom panel"
    elif target.glyph:
        phrase = f"show in the {target.glyph} {target.label} panel"
    else:
        phrase = f"show in the {target.label} panel"
    return f"{phrase} · ends zoom" if target.ends_zoom else phrase


@dataclass(frozen=True)
class DeckPick:
    """The deck the picker chose and whether it goes to the other panel."""

    deck: DeckId
    other_panel: bool
    back: bool = field(default=False, compare=False)
    """Whether the return row chose the deck. Usage recording only."""

    @property
    def command_id(self) -> str:
        """The command-palette ID of the direct command this pick equals."""
        panel = "_other" if self.other_panel else ""
        if self.back:
            return f"agents.show_last_deck{panel}"
        return f"agents.show_deck{panel}.{self.deck.value}"


class BackOrigin(StrEnum):
    """Where :func:`resolve_back_deck` got the return target."""

    LAST = "last"
    PREVIOUS = "previous"


def resolve_back_deck(
    current: DeckId, previous: DeckId | None
) -> tuple[DeckId, BackOrigin]:
    """Return the deck a return-row press should show.

    ``LAST`` when ``previous`` is in the active cycle and is not
    ``current``. Otherwise one step backward in the cycle (the same step
    as ``action_prev_deck``), tagged ``PREVIOUS``. A ``current`` outside
    the cycle returns Main / ``PREVIOUS`` and never raises.
    """
    cycle = active_deck_cycle()
    if previous is not None and previous in cycle and previous is not current:
        return previous, BackOrigin.LAST
    if current not in cycle:
        return DeckId.MAIN, BackOrigin.PREVIOUS
    return cycle_deck_id(current, -1), BackOrigin.PREVIOUS


def usable_back_keys(keys: tuple[str, ...]) -> tuple[str, ...]:
    """Drop opener alternatives that collide with picker navigation or letters."""
    reserved = set(_BACK_KEY_RESERVED)
    reserved.update(key.lower() for key in DECK_PICKER_KEYS.values())
    return tuple(key for key in keys if key.lower() not in reserved)


def pick_deck_capital(opener: str) -> str | None:
    """Return the distinct capital of a single-letter opener, else None."""
    if len(opener) != 1 or not opener.isalpha():
        return None
    capital = opener.upper()
    if capital == opener.lower():
        return None
    return capital


@dataclass(frozen=True)
class DeckPickerState:
    """Snapshot the picker acts on."""

    panel_index: int
    panel_label: str
    current: DeckId
    other: tuple[DeckId, str] | None
    availability: Mapping[DeckId, DeckAvailability]
    accents: Mapping[DeckId, str]
    other_target: _OtherPanelTarget | None = None
    previous: DeckId | None = None
    opener_display: str = "p"


@dataclass(frozen=True)
class DeckPickerRow:
    """One picker row in active-deck-cycle order."""

    deck: DeckId
    key: str
    glyph: str
    name: str
    accent: str
    count_label: str
    blurb: str
    has_content: bool | None
    is_current: bool
    other_panel_label: str | None


@dataclass(frozen=True)
class DeckPickerBackRow:
    """The return row above the deck catalog."""

    deck: DeckId
    origin: BackOrigin
    key: str
    glyph: str
    name: str
    accent: str
    count_label: str
    has_content: bool | None


def _deck_count_label(deck: DeckId, availability: object | None) -> str:
    """Return the count label for ``deck``."""
    from .availability import DeckAvailability

    if not isinstance(availability, DeckAvailability):
        return ""
    if deck is DeckId.TOOLS and (
        availability.runs_count is not None or availability.calls_count is not None
    ):
        from sase.ace.tui.tool_runs.deck import tools_picker_label

        if availability.has_content is False:
            return "empty"
        return tools_picker_label(availability.runs_count, availability.calls_count)
    if availability.has_content is False:
        return "empty"
    if availability.count is None:
        return ""
    singular, plural = DECK_COUNT_NOUNS[deck]
    count = availability.count
    noun = singular if count == 1 else plural
    return f"{count} {noun}"


def deck_picker_heading(state: DeckPickerState) -> str:
    """Return the picker heading for ``state``."""
    if state.panel_label == "deck":
        return "Choose what the deck panel shows"
    return f"Choose what the {state.panel_label} panel shows"


def build_deck_picker_rows(state: DeckPickerState) -> tuple[DeckPickerRow, ...]:
    """Build picker rows in active-deck-cycle order."""
    rows: list[DeckPickerRow] = []
    for deck in active_deck_cycle():
        avail = state.availability.get(deck)
        has_content = getattr(avail, "has_content", None)
        other_label: str | None = None
        if state.other is not None and state.other[0] is deck:
            other_label = state.other[1]
        rows.append(
            DeckPickerRow(
                deck=deck,
                key=DECK_PICKER_KEYS[deck],
                glyph=DECK_GLYPHS[deck],
                name=DECK_NAMES[deck],
                accent=state.accents.get(deck, ""),
                count_label=_deck_count_label(deck, avail),
                blurb=DECK_BLURBS[deck],
                has_content=has_content,
                is_current=deck is state.current,
                other_panel_label=other_label,
            )
        )
    return tuple(rows)


def build_deck_picker_back(state: DeckPickerState) -> DeckPickerBackRow:
    """Build the return row for ``state``."""
    deck, origin = resolve_back_deck(state.current, state.previous)
    avail = state.availability.get(deck)
    has_content = getattr(avail, "has_content", None)
    return DeckPickerBackRow(
        deck=deck,
        origin=origin,
        key=state.opener_display,
        glyph=DECK_GLYPHS[deck],
        name=DECK_NAMES[deck],
        accent=state.accents.get(deck, ""),
        count_label=_deck_count_label(deck, avail),
        has_content=has_content,
    )


__all__ = [
    "BackOrigin",
    "DeckPick",
    "DeckPickerBackRow",
    "DeckPickerRow",
    "DeckPickerState",
    "build_deck_picker_back",
    "build_deck_picker_rows",
    "deck_picker_heading",
    "deck_picker_other_hint",
    "other_panel_target",
    "panel_position_label",
    "pick_deck_capital",
    "resolve_back_deck",
    "usable_back_keys",
]
