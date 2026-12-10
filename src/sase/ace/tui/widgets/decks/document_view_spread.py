"""Spread queries and scroll landing for card-document views.

Spread first of :mod:`sase.ace.tui.widgets.decks.document_view`: scroll-derived
active card, titled-separator anchors, and the deferred spread-card land.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from textual.containers import VerticalScroll

from .main_document import CardDocument
from .main_view_blocks import sync_scrollbar_position
from .model import DeckId, RenderMode

__all__ = ["CardDocumentViewSpreadMixin"]


class CardDocumentViewSpreadMixin:
    """Spread queries and scroll landing for one card-document view."""

    _deck: DeckId
    _document: CardDocument | None
    _active_card: str | None
    _render_mode: RenderMode
    _spread_pending_card: str | None
    _spread_retry_count: int
    _spread_scroll_generation: int
    _spread_land_confirmed: bool

    if TYPE_CHECKING:

        def __getattr__(self, name: str) -> Any: ...

    def _scroll_container(self) -> VerticalScroll | None:
        parent = self.parent
        return parent if isinstance(parent, VerticalScroll) else None

    def _spread_content_width(self) -> int:
        try:
            scroll = self._scroll_container()
            if scroll is not None:
                width = int(scroll.scrollable_content_region.width)
                if width > 0:
                    return width
        except Exception:
            pass
        try:
            width = int(self.size.width)
            if width > 0:
                return width
        except Exception:
            pass
        return 0

    def adopt_spread_active(self, card_id: str) -> None:
        """Record the reader's scroll-derived spread card as the view's own."""
        document = self._document
        if (
            self._render_mode is RenderMode.SPREAD
            and document is not None
            and document.card(card_id) is not None
        ):
            self._active_card = card_id

    def spread_active_card(self) -> str | None:
        """Return the spread active card from scroll, or first while not ready."""
        document = self._document
        if document is None or not document.cards:
            return None
        first_id = document.cards[0].card_id
        width = self._spread_content_width()
        if width <= 0:
            return first_id
        try:
            pairs = self.card_anchor_rows(width=width)
        except Exception:
            pairs = None
        if not pairs:
            return first_id
        try:
            scroll = self._scroll_container()
            scroll_y = int(scroll.scroll_y) if scroll is not None else 0
        except Exception:
            scroll_y = 0
        # First card anchor is implicitly row 0; prepend it.
        ordered = [
            (first_id, 0),
            *[(cid, row) for cid, row in pairs if cid != first_id],
        ]
        # Deduplicate keeping first occurrence order sorted by row.
        seen: set[str] = set()
        deduped: list[tuple[str, int]] = []
        for cid, row in sorted(ordered, key=lambda item: item[1]):
            if cid in seen:
                continue
            seen.add(cid)
            deduped.append((cid, row))
        active: str | None = None
        for cid, row in deduped:
            if row <= scroll_y:
                active = cid
            else:
                break
        return active or first_id

    def spread_anchor_row(self, card_id: str) -> int | None:
        """Return the titled-separator row for ``card_id`` in spread mode.

        The first card has no separator, so its anchor is row 0. Later cards
        anchor on the CARD-meta separator row published by layout.
        """
        document = self._document
        if document is None or not document.cards:
            return None
        if document.cards[0].card_id == card_id:
            return 0
        width = self._spread_content_width()
        if width <= 0:
            return None
        try:
            pairs = self.card_anchor_rows(width=width)
        except Exception:
            return None
        if not pairs:
            return None
        for cid, row in pairs:
            if cid == card_id:
                return row
        return None

    def spread_body_start(self, card_id: str) -> int | None:
        """Return the body start row for ``card_id`` in spread mode.

        Body start is one row below the titled separator so spread/paged
        transition math can restore a reading offset inside the card.
        """
        document = self._document
        if document is None or not document.cards:
            return None
        if document.cards[0].card_id == card_id:
            return 0
        anchor = self.spread_anchor_row(card_id)
        if anchor is None:
            return None
        return anchor + 1

    def scroll_to_card(self, card_id: str) -> str | None:
        """Scroll ``card_id`` to the top in spread mode; return it or None."""
        document = self._document
        if document is None or document.card(card_id) is None:
            return None
        # Explicit navigation owns the scroll from here on.
        self.release_spread_hold()
        self._spread_pending_card = card_id
        self._spread_retry_count = 0
        self._spread_land_confirmed = False
        self._spread_scroll_generation += 1
        generation = self._spread_scroll_generation
        self.enable_section_layout_reserve()
        try:
            self.call_after_refresh(lambda: self._apply_spread_scroll(generation))
        except Exception:
            pass
        self._active_card = card_id
        return card_id

    def _spread_scroll_landed(self, row: int) -> bool:
        """Return whether the current layout accepted scroll target ``row``."""
        scroll = self._scroll_container()
        if scroll is None:
            return False
        try:
            current = int(scroll.scroll_y)
            max_y = int(scroll.max_scroll_y)
        except Exception:
            return False
        if max_y < row:
            return False
        return current == row

    def _request_spread_scroll_y(self, row: int) -> None:
        """Scroll immediately so layout cannot drop a deferred target."""
        scroll = self._scroll_container()
        if scroll is None:
            return
        try:
            scroll.scroll_to(y=row, animate=False, immediate=True)
        except TypeError:
            try:
                scroll.scroll_to(y=row, animate=False)
            except Exception:
                return
        except Exception:
            return
        try:
            self.call_after_refresh(lambda: sync_scrollbar_position(scroll))
        except Exception:
            pass

    def _schedule_spread_scroll(self, generation: int) -> None:
        try:
            self.call_after_refresh(lambda: self._apply_spread_scroll(generation))
        except Exception:
            pass

    def _finish_spread_scroll(self, row: int, generation: int) -> None:
        """Clear pending only after a later refresh still shows the land."""
        if self._spread_scroll_landed(row):
            if self._spread_land_confirmed:
                self._spread_pending_card = None
                self._spread_retry_count = 0
                self._spread_land_confirmed = False
                return
            self._spread_land_confirmed = True
            self._schedule_spread_scroll(generation)
            return
        self._spread_land_confirmed = False
        if self._spread_retry_count < 8:
            self._spread_retry_count += 1
            self._schedule_spread_scroll(generation)

    def _apply_spread_scroll(self, generation: int | None = None) -> None:
        if generation is not None and generation != self._spread_scroll_generation:
            # A later user navigation owns the pending card now.
            return
        card_id = self._spread_pending_card
        if card_id is None:
            return
        live_generation = self._spread_scroll_generation
        if card_id == (
            self._document.cards[0].card_id
            if self._document and self._document.cards
            else None
        ):
            self._request_spread_scroll_y(0)
            self._finish_spread_scroll(0, live_generation)
            return
        row = self.spread_anchor_row(card_id)
        if row is None:
            self._spread_land_confirmed = False
            if self._spread_retry_count < 8:
                self._spread_retry_count += 1
                self._schedule_spread_scroll(live_generation)
            return
        self._request_spread_scroll_y(row)
        self._finish_spread_scroll(row, live_generation)

    def _publish_section_layout(
        self,
        *,
        generation: int,
        width: int,
        anchors: tuple[Any, ...],
    ) -> None:
        super()._publish_section_layout(  # type: ignore[misc]
            generation=generation, width=width, anchors=anchors
        )
        try:
            # Streaming growth publishes new anchors without moving scroll_y:
            # refresh chrome only when the viewport scope key moved.
            parent = getattr(self, "parent", None)
            panel = getattr(parent, "parent", None) if parent is not None else None
            notify = getattr(panel, "_on_deck_section_layout", None)
            if callable(notify):
                notify(self._deck)
        except Exception:
            pass
        pending = self._spread_pending_card
        if pending is None:
            return
        self._spread_retry_count = 0
        self._spread_land_confirmed = False
        self._schedule_spread_scroll(self._spread_scroll_generation)
