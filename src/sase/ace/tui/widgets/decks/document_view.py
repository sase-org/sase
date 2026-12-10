"""Deck-parameterized card-document view for agent data decks.

Every card-document deck (Main today, FINAL later) shows its cards through
:class:`CardDocumentView`: paged/spread show, render-key dedupe, scroll
anchors, ``show_card``, bottom pinning, block-page projection and the deck
accent for spread separators. :class:`MainDeckView` is a thin ``MAIN``
subclass kept for compatibility.

This module is a facade: spread queries and landing live in
:mod:`sase.ace.tui.widgets.decks.document_view_spread` and the show paths
live in :mod:`sase.ace.tui.widgets.decks.document_view_show`.
"""

from __future__ import annotations

from typing import Any

from textual.containers import VerticalScroll
from textual.widgets import Static

from ..prompt_panel._section_view import SectionViewMixin
from .bottom_landing import CardDocumentBottomLandingMixin
from .delivery_hold import CardDocumentDeliveryHoldMixin
from .document_view_show import CardDocumentViewShowMixin
from .document_view_spread import CardDocumentViewSpreadMixin
from .main_document import CardDocument
from .main_view_blocks import CardDocumentViewBlocksMixin, sync_scrollbar_position
from .model import DeckId, RenderMode

__all__ = ["CardDocumentView"]


class CardDocumentView(
    CardDocumentViewShowMixin,
    CardDocumentViewSpreadMixin,
    CardDocumentBottomLandingMixin,
    CardDocumentDeliveryHoldMixin,
    CardDocumentViewBlocksMixin,
    SectionViewMixin,
    Static,
):
    """One card-document view that lives inside a VerticalScroll."""

    def __init__(self, deck: DeckId = DeckId.MAIN, **kwargs: Any) -> None:
        """Initialize the card-document view for ``deck``."""
        super().__init__(**kwargs)
        self._deck = deck
        self._document: CardDocument | None = None
        self._active_card: str | None = None
        self._last_render_key: tuple[object, ...] | None = None
        self._previous_subject: object | None = None
        self._subject_seen: bool = False
        self._render_mode: RenderMode = RenderMode.PAGED
        self._spread_pending_card: str | None = None
        self._spread_retry_count: int = 0
        self._spread_scroll_generation: int = 0
        self._spread_land_confirmed: bool = False
        self._init_block_view_state()
        self._init_delivery_hold_state()

    @property
    def deck(self) -> DeckId:
        """Return the card-document deck this view shows."""
        return self._deck

    @property
    def active_card_id(self) -> str | None:
        """Return the active card id."""
        return self._active_card

    @property
    def render_mode(self) -> RenderMode:
        """Return the current card-document render mode."""
        return self._render_mode

    def host_preferred_card(self, fallback: str | None) -> str | None:
        """Return the hosting panel's live sticky card for this view's deck.

        A reachable host's ``None`` is authoritative ("no explicit choice");
        ``fallback`` is returned only when there is no host, no method, or
        the lookup raises (including ``LookupError``).
        """
        try:
            parent = getattr(self, "parent", None)
            panel = getattr(parent, "parent", None) if parent is not None else None
            if panel is None:
                return fallback
            method = getattr(panel, "sticky_card_for", None)
            if not callable(method):
                return fallback
            try:
                return method(self._deck)
            except LookupError:
                return fallback
            except Exception:
                return fallback
        except Exception:
            return fallback

    def _scroll_main_to_top(self) -> None:
        """Reset the document scroll to the top (kept for compatibility)."""
        self._scroll_document_to_top()

    def _scroll_document_to_top(self) -> None:
        """Reset the document scroll to the top, ignoring unmounted state."""
        try:
            parent = self.parent  # type: ignore[attr-defined]
            if isinstance(parent, VerticalScroll):
                # Immediate so the watcher pushes position while the bar is
                # still shown; the deferred sync covers the layout shrink
                # that hides the bar before clamping scroll_y.
                parent.scroll_to(y=0, animate=False, immediate=True)
                try:
                    self.call_after_refresh(  # type: ignore[attr-defined]
                        lambda: sync_scrollbar_position(parent)
                    )
                except Exception:
                    pass
        except Exception:
            pass
