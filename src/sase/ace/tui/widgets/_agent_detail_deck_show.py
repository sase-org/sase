"""Deck showing, card stickiness, cycling, and picker for AgentDetail."""

from __future__ import annotations

import logging
from typing import Any

from .decks.main_document import MainDeckDocument
from .decks.model import DeckId, cycle_card_id

log = logging.getLogger(__name__)


class AgentDetailDeckShowMixin:
    """Mixin showing decks, sticking cards, cycling, and picking decks."""

    _main_deck_document: MainDeckDocument
    _current_agent: Any | None
    _current_record_subject: Any | None
    _current_attempt_number: int | None
    _agent_detail_generation: int

    def show_deck(self, panel_index: int, deck: DeckId) -> None:
        """Show ``deck`` on ``panel_index`` and load it for the current subject."""
        area = self.deck_area  # type: ignore[attr-defined]
        try:
            siblings = [
                p
                for p in area.visible_panels()
                if p.deck is deck and p.panel_index != panel_index
            ]
        except Exception:
            siblings = []
        is_duplicate = bool(siblings)
        if deck is not DeckId.MAIN:
            try:
                self._clear_main_context_landing_for_pane(  # type: ignore[attr-defined]
                    panel_index
                )
            except Exception:
                pass
        area.set_panel_deck(panel_index, deck)
        panel = area.panel(panel_index)
        agent = self._current_agent
        attempt_number = self._current_attempt_number
        record_subject = getattr(self, "_current_record_subject", None)
        if agent is None:
            if deck is DeckId.RECORD and record_subject is not None:
                try:
                    preferred = self._record_preferred_card(panel)  # type: ignore[attr-defined]
                except Exception:
                    preferred = None
                try:
                    panel.record_view.show_subject(
                        record_subject,
                        generation=self._agent_detail_generation,
                        preferred_card=preferred,
                    )
                except Exception:
                    pass
                self._deck_refresh_availability()  # type: ignore[attr-defined]
                try:
                    panel.refresh_chrome()
                except Exception:
                    pass
                try:
                    self._notify_deck_state_changed()  # type: ignore[attr-defined]
                except Exception:
                    pass
                return
            try:
                panel.refresh_chrome()
            except Exception:
                pass
            return
        if deck is DeckId.MAIN:
            try:
                preferred = area.state.panels[panel_index].preferred_card_for(deck)
            except Exception:
                preferred = None
            try:
                preferred = self.effective_main_preferred_card(  # type: ignore[attr-defined]
                    panel_index, preferred
                )
            except Exception:
                pass
            try:
                panel.show_main_document(
                    self._main_deck_document, preferred_card=preferred
                )
            except Exception:
                pass
            try:
                self._maybe_apply_main_context_landing()  # type: ignore[attr-defined]
            except Exception:
                pass
        elif deck is DeckId.FILES:
            if is_duplicate:
                try:
                    loader = getattr(self, "_load_files_panel_from_cache", None)
                    if callable(loader) and loader(panel, agent):
                        self._deck_refresh_availability()  # type: ignore[attr-defined]
                        try:
                            panel.refresh_chrome()
                        except Exception:
                            pass
                        return
                except Exception:
                    pass
            from ._agent_detail_files import load_deck_file_view

            try:
                load_deck_file_view(
                    panel.file_view,
                    agent,
                    attempt_number=attempt_number,
                    stale_threshold_seconds=10,
                )
            except Exception:
                pass
        elif deck is DeckId.TOOLS:
            if is_duplicate:
                try:
                    loader = getattr(self, "_load_tools_panel_from_cache", None)
                    if callable(loader) and loader(panel, agent):
                        self._deck_refresh_availability()  # type: ignore[attr-defined]
                        try:
                            panel.refresh_chrome()
                        except Exception:
                            pass
                        return
                except Exception:
                    pass
            from ..llm_calls import supports_slow_tool_sources

            try:
                if (
                    attempt_number is None
                    and not agent.is_clan_container
                    and not agent.is_named_proc
                    and supports_slow_tool_sources(agent)
                ):
                    panel.tools_view.update_display(agent)
                else:
                    panel.tools_view.show_empty()
            except Exception:
                pass
        elif deck is DeckId.FINAL:
            try:
                preferred = self._final_preferred_card(panel)  # type: ignore[attr-defined]
            except Exception:
                preferred = None
            try:
                panel.final_view.update_display(
                    agent,
                    attempt_number=attempt_number,
                    generation=self._agent_detail_generation,
                    preferred_card=preferred,
                )
            except Exception:
                pass
        elif deck is DeckId.RECORD:
            try:
                preferred = self._record_preferred_card(panel)  # type: ignore[attr-defined]
            except Exception:
                preferred = None
            try:
                panel.record_view.update_display(
                    agent,
                    attempt_number=attempt_number,
                    generation=self._agent_detail_generation,
                    preferred_card=preferred,
                    **self._record_display_kwargs(agent),  # type: ignore[attr-defined]
                )
            except Exception:
                pass
        else:
            log.warning("Unknown deck %r in show_deck; falling back to Main", deck)
            self.show_deck(panel_index, DeckId.MAIN)
            return
        self._deck_refresh_availability()  # type: ignore[attr-defined]
        try:
            panel.refresh_chrome()
        except Exception:
            pass
        try:
            self._notify_deck_state_changed()  # type: ignore[attr-defined]
        except Exception:
            pass

    def set_deck_preferred_card(
        self,
        panel_index: int,
        card_id: str | None,
        deck: DeckId | None = None,
    ) -> None:
        """Delegate preferred-card updates to the deck area.

        The card sticks under ``deck`` (default: the panel's own deck) so
        each deck keeps its own sticky card.
        """
        try:
            self.deck_area.set_preferred_card(panel_index, card_id, deck)  # type: ignore[attr-defined]
        except Exception:
            pass
        try:
            self._notify_deck_state_changed()  # type: ignore[attr-defined]
        except Exception:
            pass

    def cycle_focused_deck_card(self, direction: int) -> str | None:
        """Cycle cards in the focused panel; the shown deck's choice sticks."""
        self._clear_main_context_landing()  # type: ignore[attr-defined]
        try:
            area = self.deck_area  # type: ignore[attr-defined]
            panel = area.focused_panel()
        except Exception:
            return None
        try:
            shown = panel.cycle_card(direction)
        except Exception:
            shown = None
        if shown is None:
            shown = self._apply_ready_deck_card(panel, direction)
        if shown is not None:
            try:
                index = panel.panel_index
            except Exception:
                return shown
            try:
                deck = panel.deck
            except Exception:
                deck = None
            if deck is DeckId.TOOLS:
                self._remember_deck_preferred_card(index, shown, DeckId.TOOLS)
            else:
                self.set_deck_preferred_card(index, shown)
            # The preferred-card update re-shows the Main document; arm the
            # Reply bottom landing after that re-show covers both cycle_card
            # and the ready-deck fallback.
            try:
                panel.land_main_reply_bottom()  # type: ignore[attr-defined]
            except Exception:
                pass
        return shown

    def _apply_ready_deck_card(self, panel: Any, direction: int) -> str | None:
        """Apply a dropped Main card switch whose document is already ready.

        ``cycle_card`` shows through the view's stored document. When that
        copy lags the panel document (a re-show scheduled off the pump has
        not applied yet under load), the keystroke is silently dropped even
        though the panel already holds both cards. Push the panel document
        with the cycled card as preferred instead of losing the press.
        """
        try:
            if panel.deck is not DeckId.MAIN:
                return None
            document = panel._main_document
            ids = [card.card_id for card in document.cards]
            if len(ids) < 2:
                return None
            try:
                active = panel.main_view.active_card_id
            except Exception:
                active = None
            if active is None:
                try:
                    active = panel._main_active_card
                except Exception:
                    active = None
            next_id = cycle_card_id(ids, active, direction)
            if next_id is None or next_id == active:
                return None
            if document.card(next_id) is None:
                return None
            return panel.show_main_document(document, preferred_card=next_id)
        except Exception:
            return None

    def _remember_deck_preferred_card(
        self,
        panel_index: int,
        card_id: str | None,
        deck: DeckId | None = None,
    ) -> None:
        """Record the preferred card without re-showing the Main document.

        Block-only swaps already show the owning card; only the stickiness
        record needs updating so later subjects land on this card. The card
        sticks under ``deck`` (default: the panel's own deck).
        """
        try:
            self.deck_area.set_preferred_card_state(panel_index, card_id, deck)  # type: ignore[attr-defined]
        except Exception:
            pass
        try:
            self._notify_deck_state_changed()  # type: ignore[attr-defined]
        except Exception:
            pass

    def cycle_focused_card_block(self, direction: int) -> bool:
        """Cycle card blocks in the focused panel; the owning card sticks."""
        self._clear_main_context_landing()  # type: ignore[attr-defined]
        try:
            area = self.deck_area  # type: ignore[attr-defined]
            panel = area.focused_panel()
        except Exception:
            return False
        try:
            moved = panel.cycle_block(direction)
        except Exception:
            return False
        if not moved:
            return False
        try:
            index = panel.panel_index
        except Exception:
            return True
        try:
            active = panel.active_deck_card()
        except Exception:
            try:
                active = panel.active_main_card()
            except Exception:
                active = None
        self._remember_deck_preferred_card(index, active)
        return True

    def select_focused_card_block(self, block_id: str | None) -> bool:
        """Select a card block in the focused panel; the owning card sticks."""
        self._clear_main_context_landing()  # type: ignore[attr-defined]
        try:
            area = self.deck_area  # type: ignore[attr-defined]
            panel = area.focused_panel()
        except Exception:
            return False
        try:
            moved = panel.select_block(block_id)
        except Exception:
            return False
        if not moved:
            return False
        try:
            index = panel.panel_index
        except Exception:
            return True
        try:
            active = panel.active_deck_card()
        except Exception:
            try:
                active = panel.active_main_card()
            except Exception:
                active = None
        self._remember_deck_preferred_card(index, active)
        return True

    def cycle_focused_deck(self, direction: int) -> None:
        """Cycle the focused panel to the next/previous deck (wraps)."""
        from .decks.model import cycle_deck_id

        try:
            area = self.deck_area  # type: ignore[attr-defined]
            panel = area.focused_panel()
            index = panel.panel_index
        except Exception:
            return
        try:
            self.show_deck(index, cycle_deck_id(panel.deck, direction))
        except Exception:
            pass

    def deck_picker_state(self) -> Any | None:
        """Snapshot the focused panel for the deck picker, or None."""
        from .decks.layout import is_zoomed
        from .decks.picker import (
            DeckPickerState,
            other_panel_target,
            panel_position_label,
        )

        try:
            area = self.deck_area  # type: ignore[attr-defined]
            state = area.state
            focused = area.focused_panel()
            panel_index = focused.panel_index
            current = focused.deck
            availability = dict(focused.availability)
            accents = dict(focused.deck_accents())
            panel_label = panel_position_label(state, panel_index)
            other: tuple[DeckId, str] | None = None
            if not is_zoomed(state):
                try:
                    visible = area.visible_panels()
                except Exception:
                    visible = ()
                if len(visible) > 1:
                    for candidate in visible:
                        try:
                            candidate_index = candidate.panel_index
                        except Exception:
                            continue
                        if candidate_index != panel_index:
                            try:
                                other = (
                                    candidate.deck,
                                    panel_position_label(state, candidate_index),
                                )
                            except Exception:
                                other = None
                            break
            try:
                previous = state.panels[panel_index].previous_deck
            except Exception:
                previous = None
            opener_display = "p"
            try:
                from ..keymaps import key_display_name, split_key_alternatives
                from ..keymaps.key_validation import is_unbound_key

                registry = getattr(self.app, "_keymap_registry", None)  # type: ignore[attr-defined]
                configured = getattr(getattr(registry, "app", None), "pick_deck", "")
                raw = str(configured) if configured else ""
                alts = tuple(
                    k
                    for k in split_key_alternatives(raw)
                    if k and not is_unbound_key(k)
                )
                opener_display = key_display_name(alts[0]) if alts else ""
            except Exception:
                opener_display = "p"
            return DeckPickerState(
                panel_index=panel_index,
                panel_label=panel_label,
                current=current,
                other=other,
                availability=availability,
                accents=accents,
                other_target=other_panel_target(state, panel_index),
                previous=previous,
                opener_display=opener_display,
            )
        except Exception:
            return None

    def apply_picked_deck(self, panel_index: int | None, deck: DeckId) -> bool:
        """Show ``deck`` on the resolved panel; False when already showing."""
        try:
            area = self.deck_area  # type: ignore[attr-defined]
        except Exception:
            return False
        try:
            visible_indices = {p.panel_index for p in area.visible_panels()}
        except Exception:
            visible_indices = set()
        try:
            focused_index = area.focused_panel().panel_index
        except Exception:
            return False
        if panel_index is not None and panel_index in visible_indices:
            index = panel_index
        else:
            index = focused_index
        try:
            if area.panel(index).deck is deck:
                return False
        except Exception:
            return False
        try:
            self.show_deck(index, deck)
        except Exception:
            return False
        return True


__all__ = ["AgentDetailDeckShowMixin"]
