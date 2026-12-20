"""Card-document deck host accessors for ``DeckPanel``.

A card-document deck renders its cards through a
:class:`~sase.ace.tui.widgets.decks.document_view.CardDocumentView` with
spread/paged modes, scroll anchors and card blocks. Main, FINAL,
RECORD, and Tools (its ``⚒ Runs`` card) are the card-document decks.
Membership is explicit (never "not Files") per the shared deck-view
rules.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .model import DeckId

if TYPE_CHECKING:
    from .document_view import CardDocumentView
    from .main_document import CardDocument


#: Card-document decks in cycle order.
CARD_DOCUMENT_DECKS: tuple[DeckId, ...] = (
    DeckId.MAIN,
    DeckId.FINAL,
    DeckId.TOOLS,
    DeckId.RECORD,
)


def is_card_document_deck(deck: DeckId) -> bool:
    """Return whether ``deck`` is a card-document deck."""
    return deck in CARD_DOCUMENT_DECKS


def resolve_document_deck(deck: DeckId) -> DeckId:
    """Return the card-document deck backing ``deck`` (exhaustive).

    Every :class:`DeckId` has an explicit arm: Main, FINAL, RECORD,
    and Tools resolve to themselves, while Files (which pages file
    lists, not card documents) shares Main's host, as the legacy
    wrappers did. There is no ``else`` fall-through.
    """
    match deck:
        case DeckId.MAIN:
            return DeckId.MAIN
        case DeckId.FINAL:
            return DeckId.FINAL
        case DeckId.TOOLS:
            return DeckId.TOOLS
        case DeckId.RECORD:
            return DeckId.RECORD
        case DeckId.FILES:
            return DeckId.MAIN


def spread_block_card(
    document: Any,
    preferred: str | None = None,
    *,
    fallback_to_any: bool = False,
) -> Any | None:
    """Return the deck-spread card with blocks (preferred wins).

    A present, blockless preferred card is an intentional choice for landing
    and follow paths, so those callers must not silently jump to a different
    card. Explicit block navigation may set ``fallback_to_any`` to keep
    stepping available from a blockless card.
    """
    try:
        if preferred is not None:
            card = document.card(preferred)
            if card is not None:
                if bool(card.has_block_navigation):
                    return card
                if not fallback_to_any:
                    return None
    except Exception:
        pass
    try:
        for card in document.cards:
            if bool(getattr(card, "has_block_navigation", False)):
                return card
    except Exception:
        pass
    return None


class DeckPanelCardDocumentsMixin:
    """Host accessors routing a deck to its card-document view and document."""

    _panel_index: int
    _deck: DeckId
    _main_active_card: str | None
    _document_active_cards: dict[DeckId, str | None]

    if TYPE_CHECKING:

        def __getattr__(self, name: str) -> Any: ...

    def _init_document_host_state(self) -> None:
        self._document_active_cards = {}

    def document_view(self, deck: DeckId) -> CardDocumentView:
        """Return the card-document view for ``deck`` (raises ``KeyError``).

        The Tools arm returns the Runs view only while the Runs card
        is active; while ``llm-calls`` is active there is no
        card-document view, so it raises like an unknown deck.
        """
        match deck:
            case DeckId.MAIN:
                return self.main_view  # type: ignore[attr-defined]
            case DeckId.FINAL:
                return self.final_view  # type: ignore[attr-defined]
            case DeckId.RECORD:
                return self.record_view  # type: ignore[attr-defined]
            case DeckId.TOOLS:
                try:
                    active = self.active_tools_card()  # type: ignore[attr-defined]
                except Exception:
                    active = None
                if active == "runs":
                    return self.tool_runs_view  # type: ignore[attr-defined]
                raise KeyError(f"no card-document view for deck: {deck!r}")
            case DeckId.FILES:
                raise KeyError(f"no card-document view for deck: {deck!r}")

    def document_for(self, deck: DeckId) -> CardDocument:
        """Return the stored card document for ``deck`` (raises ``KeyError``).

        The Tools arm returns the Runs document only while the Runs
        card is active, mirroring :meth:`document_view`.
        """
        match deck:
            case DeckId.MAIN:
                return self._main_document  # type: ignore[attr-defined]
            case DeckId.FINAL:
                return self._final_document  # type: ignore[attr-defined]
            case DeckId.RECORD:
                return self._record_document  # type: ignore[attr-defined]
            case DeckId.TOOLS:
                try:
                    active = self.active_tools_card()  # type: ignore[attr-defined]
                except Exception:
                    active = None
                if active == "runs":
                    return self._tool_runs_document  # type: ignore[attr-defined]
                raise KeyError(f"no card document for deck: {deck!r}")
            case DeckId.FILES:
                raise KeyError(f"no card document for deck: {deck!r}")

    def card_document_host(
        self, deck: DeckId
    ) -> tuple[CardDocumentView, CardDocument, DeckId] | None:
        """Return ``(view, document, deck)`` for card-document decks, else None."""
        if not is_card_document_deck(deck):
            return None
        try:
            return (self.document_view(deck), self.document_for(deck), deck)
        except Exception:
            return None

    def active_document_card(self, deck: DeckId) -> str | None:
        """Return the active card id for ``deck`` without reaching into privates."""
        if deck is DeckId.MAIN:
            try:
                return self.main_view.active_card_id  # type: ignore[attr-defined]
            except Exception:
                pass
            try:
                return self._main_active_card
            except Exception:
                return None
        try:
            host = self.card_document_host(deck)
        except Exception:
            host = None
        if host is not None:
            try:
                return host[0].active_card_id
            except Exception:
                pass
        try:
            return self._document_active_cards.get(deck)
        except Exception:
            return None

    def sticky_card_for(self, deck: DeckId) -> str | None:
        """Return this panel's sticky card for ``deck`` from the deck area.

        The deck area state is the single source of truth; background
        repaints must re-read it at paint time instead of reusing a cached
        copy. Raises ``LookupError`` when there is no hosting area or no
        session for this pane (for example a headless ``DeckPanel(0)`` in
        unit tests) so callers can tell "no host" apart from "host has no
        sticky card" (``None``).
        """
        try:
            panel_index = self._panel_index
        except Exception as exc:
            raise LookupError("no hosting area for sticky card") from exc
        try:
            parent = getattr(self, "parent", None)
            state = getattr(parent, "state", None) if parent is not None else None
            panels = getattr(state, "panels", None) if state is not None else None
            if panels is None:
                raise LookupError("no hosting area for sticky card")
            try:
                panel_state = panels[panel_index]
            except Exception as exc:
                raise LookupError(f"no session for pane {panel_index!r}") from exc
            return panel_state.preferred_card_for(deck)
        except LookupError:
            raise
        except Exception as exc:
            raise LookupError("no hosting area for sticky card") from exc

    def _stored_document_active(self, deck: DeckId) -> str | None:
        """Return the stored (non-view) active card for ``deck``."""
        if deck is DeckId.MAIN:
            return self._main_active_card
        try:
            return self._document_active_cards.get(deck)
        except Exception:
            return None

    def _store_document_active(self, deck: DeckId, card_id: str | None) -> None:
        """Store the active card for ``deck``."""
        if deck is DeckId.MAIN:
            try:
                pending = getattr(self.main_view, "_spread_pending_card", None)
            except Exception:
                pending = None
            if pending is not None:
                # Keep the in-flight spread target until layout proves it.
                self._main_active_card = pending
                return
            self._main_active_card = card_id
            return
        try:
            self._document_active_cards[deck] = card_id
        except Exception:
            pass

    def _watch_document_scroll(self, deck: DeckId) -> None:
        """Watch ``deck``'s scroll container for scroll-derived card updates."""
        from textual.containers import VerticalScroll

        try:
            scroll = self.query_one(  # type: ignore[attr-defined]
                f"#agent-deck-panel-{self._panel_index}-{deck.value}-scroll",
                VerticalScroll,
            )
            if deck is DeckId.MAIN:
                self.watch(scroll, "scroll_y", self._on_main_scroll_y, init=False)  # type: ignore[attr-defined]
            else:
                # Textual dispatches watchers by signature arity, counting
                # defaulted parameters, so the callback must take exactly
                # (old, new) and must not use `_x=value` default binding.
                def handler(old: float, new: float) -> None:
                    self._on_document_scroll_y(deck, old, new)

                self.watch(scroll, "scroll_y", handler, init=False)  # type: ignore[attr-defined]
        except Exception:
            pass

    def _on_document_scroll_y(self, deck: DeckId, _old: float, _new: float) -> None:
        """Handle scroll updates for any card-document deck."""
        if self._deck is not deck:
            return
        if deck is DeckId.MAIN:
            try:
                self._on_main_scroll_y(_old, _new)  # type: ignore[attr-defined]
            except Exception:
                pass
            return
        spread = False
        try:
            spread = bool(self.is_spread(deck))  # type: ignore[attr-defined]
        except Exception:
            spread = False
        if spread:
            try:
                derived = self.spread_active_for(deck)  # type: ignore[attr-defined]
            except Exception:
                derived = None
            if derived is not None and derived != self._stored_document_active(deck):
                # The here-card changed, so the scope key moved: refresh.
                self._store_document_active(deck, derived)
                try:
                    self.refresh_chrome()  # type: ignore[attr-defined]
                except Exception:
                    pass
            else:
                # Same here-card: refresh only when the scope key moves.
                try:
                    self._refresh_chrome_if_scope_changed()  # type: ignore[attr-defined]
                except Exception:
                    pass
        else:
            # Paged FINAL/RECORD/TOOLS: the only scroll-driven chrome is the
            # at-bottom flip of the continuation cue.
            try:
                self._refresh_chrome_if_scope_changed()  # type: ignore[attr-defined]
            except Exception:
                pass
        try:
            self.sync_document_spread_block_cursor(deck)  # type: ignore[attr-defined]
        except Exception:
            pass


__all__ = [
    "CARD_DOCUMENT_DECKS",
    "DeckPanelCardDocumentsMixin",
    "is_card_document_deck",
    "resolve_document_deck",
    "spread_block_card",
]
