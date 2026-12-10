"""Block-mode decision and paged block navigation for ``DeckPanel``.

Main-only wrappers over
:class:`~sase.ace.tui.widgets.decks.document_blocks.DeckPanelDocumentBlocksMixin`,
which holds the deck-parameterized implementation. ``card_blocks_navigable``
is a cached O(1) predicate for key gating.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .block_model import SpreadFollowState
from .block_rail import BlockRail, BlockRailEntry
from .card_documents import resolve_document_deck, spread_block_card
from .document_blocks import DeckPanelDocumentBlocksMixin
from .model import DeckId, RenderMode


class DeckPanelBlocksMixin(DeckPanelDocumentBlocksMixin):
    """Per-panel block mode, navigation and availability for Main decks."""

    _panel_index: int
    _deck: DeckId
    _block_mode: RenderMode
    _block_mode_key: tuple[object, ...] | None
    _block_mode_measured: bool
    _block_navigable: bool
    _main_active_card: str | None

    if TYPE_CHECKING:

        def __getattr__(self, name: str) -> Any: ...

    def _init_block_panel_state(self) -> None:
        self._block_mode = RenderMode.PAGED
        self._block_mode_key = None
        self._block_mode_measured = False
        self._block_navigable = False

    def _block_settings_max_screens(self) -> float:
        return self._document_block_settings_max_screens()

    def _decide_block_mode(self, document: Any, card: Any) -> RenderMode:
        """Decide the block mode for ``card`` shown alone (§3.3)."""
        return self.decide_document_block_mode(DeckId.MAIN, document, card)

    def _schedule_block_redecision(self) -> None:
        """Retry one unmeasured block decision after layout settles."""
        self.schedule_document_block_redecision(DeckId.MAIN)

    def _block_mode_for_card(
        self, document: Any, card_id: str | None
    ) -> RenderMode | None:
        """Return the decided block mode, or None for the legacy render."""
        return self.document_block_mode_for_card(DeckId.MAIN, document, card_id)

    def _show_main_paged(
        self,
        document: Any,
        preferred_card: str | None,
        mode: RenderMode,
        *,
        new_subject: bool = False,
    ) -> str | None:
        """Show a paged Main document with block projection when navigable."""
        try:
            return self.show_document_paged(  # type: ignore[attr-defined]
                DeckId.MAIN, document, preferred_card, mode, new_subject=new_subject
            )
        except TypeError:
            return self.show_document_paged(  # type: ignore[attr-defined]
                DeckId.MAIN, document, preferred_card, mode
            )

    def _spread_block_card(
        self, document: Any, preferred: str | None = None
    ) -> Any | None:
        """Return the deck-spread card with blocks (preferred wins)."""
        return spread_block_card(document, preferred)

    def _land_deck_spread_on_blocks(self, document: Any, preferred: str | None) -> bool:
        """Sticky-Reply chat-log landing for a deck-spread document."""
        return self.land_document_spread_on_blocks(DeckId.MAIN, document, preferred)

    def _capture_main_spread_follow(
        self, previous_document: Any, preferred_card: str | None
    ) -> tuple[SpreadFollowState | None, str | None]:
        """Classify the reader before a same-subject spread refresh.

        Runs before the new content lands (which clears the published anchors).
        A parked reader's cursor stops following here, before the refresh
        reconciles cursors, so a newly arrived block is announced instead of
        marked seen.
        """
        try:
            if bool(getattr(self.main_view, "is_pinned_to_bottom", False)):
                return (None, None)
            if previous_document is None or previous_document.partial:
                return (None, None)
            card = self._spread_block_card(previous_document, preferred_card)
            if card is None:
                return (None, None)
            state = self.main_view.spread_follow_state(card)
            if state is SpreadFollowState.PARKED:
                self.main_view.park_block_cursor(card.card_id)
            return (state, card.newest_block_id)
        except Exception:
            return (None, None)

    def _cycle_spread_block(self, direction: int) -> bool:
        """Anchor-motion step for spread decks and block-spread cards."""
        return self.cycle_document_spread_block(DeckId.MAIN, direction)

    def _select_spread_block(self, block_id: str | None) -> bool:
        """Direct selection for spread decks and block-spread cards."""
        return self.select_document_spread_block(DeckId.MAIN, block_id)

    def cycle_block(self, direction: int) -> bool:
        """Step the active card one block; False when a no-op."""
        if self._deck is DeckId.FINAL:
            return bool(self.cycle_document_block(DeckId.FINAL, direction))
        if self._deck is DeckId.RECORD:
            return bool(self.cycle_document_block(DeckId.RECORD, direction))
        if self._deck is DeckId.TOOLS:
            return bool(self.cycle_document_block(DeckId.TOOLS, direction))
        return self.cycle_document_block(DeckId.MAIN, direction)

    def select_block(self, block_id: str | None) -> bool:
        """Select ``block_id`` on the active card; False when a no-op."""
        if self._deck is DeckId.FINAL:
            return bool(self.select_document_block(DeckId.FINAL, block_id))
        if self._deck is DeckId.RECORD:
            return bool(self.select_document_block(DeckId.RECORD, block_id))
        if self._deck is DeckId.TOOLS:
            return bool(self.select_document_block(DeckId.TOOLS, block_id))
        return self.select_document_block(DeckId.MAIN, block_id)

    @property
    def card_blocks_navigable(self) -> bool:
        """Return the cached card-block navigation predicate (O(1)).

        FINAL and Tools have no cached predicate; their small documents
        compute live from the current deck instead.
        """
        if self._deck is DeckId.FINAL:
            try:
                return bool(self.compute_document_block_navigable(DeckId.FINAL))
            except Exception:
                return False
        if self._deck is DeckId.RECORD:
            try:
                return bool(self.compute_document_block_navigable(DeckId.RECORD))
            except Exception:
                return False
        if self._deck is DeckId.TOOLS:
            try:
                return bool(self.compute_document_block_navigable(DeckId.TOOLS))
            except Exception:
                return False
        return self.document_blocks_navigable(DeckId.MAIN)

    def active_block_id(self, card_id: str) -> str | None:
        """Return the view's active block id for ``card_id``."""
        if self._deck is DeckId.FINAL:
            return self.active_document_block_id(DeckId.FINAL, card_id)
        if self._deck is DeckId.RECORD:
            return self.active_document_block_id(DeckId.RECORD, card_id)
        if self._deck is DeckId.TOOLS:
            return self.active_document_block_id(DeckId.TOOLS, card_id)
        return self.active_document_block_id(DeckId.MAIN, card_id)

    def arrived_block_ids(self, card_id: str) -> tuple[str, ...]:
        """Return the view's unseen block ids for ``card_id``."""
        if self._deck is DeckId.FINAL:
            return self.arrived_document_block_ids(DeckId.FINAL, card_id)
        if self._deck is DeckId.RECORD:
            return self.arrived_document_block_ids(DeckId.RECORD, card_id)
        if self._deck is DeckId.TOOLS:
            return self.arrived_document_block_ids(DeckId.TOOLS, card_id)
        return self.arrived_document_block_ids(DeckId.MAIN, card_id)

    def block_mode_for_active_card(self) -> RenderMode | None:
        """Return the view's decided block mode for the active card."""
        if self._deck is DeckId.FINAL:
            return self.document_block_mode_for_active_card(DeckId.FINAL)
        if self._deck is DeckId.RECORD:
            return self.document_block_mode_for_active_card(DeckId.RECORD)
        if self._deck is DeckId.TOOLS:
            return self.document_block_mode_for_active_card(DeckId.TOOLS)
        return self.document_block_mode_for_active_card(DeckId.MAIN)

    def _needs_block_refresh(self) -> bool:
        """Return whether a stable paged deck should re-decide block mode."""
        if self._deck is DeckId.FINAL:
            return self.needs_document_block_refresh(DeckId.FINAL)
        if self._deck is DeckId.RECORD:
            return self.needs_document_block_refresh(DeckId.RECORD)
        if self._deck is DeckId.TOOLS:
            return self.needs_document_block_refresh(DeckId.TOOLS)
        return self.needs_document_block_refresh(DeckId.MAIN)

    def _compute_block_navigable(self) -> bool:
        """Recompute whether card-block navigation is available."""
        if self._deck is DeckId.FINAL:
            return self.compute_document_block_navigable(DeckId.FINAL)
        if self._deck is DeckId.RECORD:
            return self.compute_document_block_navigable(DeckId.RECORD)
        if self._deck is DeckId.TOOLS:
            return self.compute_document_block_navigable(DeckId.TOOLS)
        return self.compute_document_block_navigable(DeckId.MAIN)

    def _block_rail_widget(self) -> BlockRail | None:
        """Return the pre-composed rail widget, if it is mounted."""
        try:
            return self.query_one(BlockRail)  # type: ignore[attr-defined]
        except Exception:
            return None

    def _block_key_hint(self) -> tuple[str, str]:
        """Return the live ``(prev, next)`` block key display names.

        Falls back to the ``(`` / ``)`` defaults when no keymap is available.
        """
        return self.document_block_key_hint()

    def _block_rail_card(self) -> Any | None:
        """Return the rail's card, or None when the rail must be hidden.

        The rail shows only when the shown deck is a paged card-document
        deck, the active card has two or more blocks, the document is a
        full paint of the current subject, and neither the search overlay
        nor the empty state is shown.
        """
        return self.document_block_rail_card(resolve_document_deck(self._deck))

    def _block_rail_cue(
        self, entries: list[BlockRailEntry], active_id: str | None
    ) -> str | None:
        """Return the rail's block-mode cue from the host's actual mode.

        Deck-aware wrapper over
        :meth:`~sase.ace.tui.widgets.decks.document_rail.DeckPanelDocumentRailMixin.document_block_rail_cue`.
        """
        return self.document_block_rail_cue(
            resolve_document_deck(self._deck), entries, active_id
        )

    def _sync_block_rail(self) -> None:
        """Show, refresh or hide the one-row block rail (never raises)."""
        self.sync_document_block_rail(resolve_document_deck(self._deck))

    def _sync_block_navigable(self) -> None:
        """Refresh the cached predicate; poke the footer when it flips."""
        self.sync_document_block_navigable(resolve_document_deck(self._deck))


__all__ = ["DeckPanelBlocksMixin"]
