"""Deck-parameterized card-document view for agent data decks.

Every card-document deck (Main today, FINAL later) shows its cards through
:class:`CardDocumentView`: paged/spread show, render-key dedupe, scroll
anchors, ``show_card``, bottom pinning, block-page projection and the deck
accent for spread separators. :class:`MainDeckView` is a thin ``MAIN``
subclass kept for compatibility.
"""

from __future__ import annotations

from typing import Any

from rich.console import Group
from rich.text import Text
from textual.containers import VerticalScroll
from textual.widgets import Static

from ..prompt_panel._section_view import SectionViewMixin
from .bottom_landing import CardDocumentBottomLandingMixin
from .delivery_hold import CardDocumentDeliveryHoldMixin
from .main_document import CardDocument
from .main_view_blocks import CardDocumentViewBlocksMixin, sync_scrollbar_position
from .model import DeckId, RenderMode, resolve_active_card
from .separators import card_separator_for


class CardDocumentView(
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

    def show_card(
        self,
        card_id: str,
        *,
        block_mode: RenderMode | None = None,
        land_bottom: bool = False,
    ) -> str | None:
        """Activate ``card_id`` from the stored document; return it or None."""
        document = self._document
        if document is None:
            return None
        card = document.card(card_id)
        if card is None:
            return None
        if self._render_mode is RenderMode.SPREAD:
            return self.scroll_to_card(card_id)
        try:
            blocks_enabled = block_mode is not None and not document.partial
        except Exception:
            blocks_enabled = False
        if blocks_enabled:
            try:
                self._reconcile_block_cursors(document, new_subject=False, enabled=True)
            except Exception:
                pass
        projection = None
        if blocks_enabled:
            try:
                projection = self._project_block_content(document, card, block_mode)
            except Exception:
                projection = None
        identity: tuple[object, ...]
        render_key: tuple[object, ...]
        if projection is None:
            identity = (document.subject, card_id, "paged")
            render_key = (document.digest, card_id, document.partial, "paged")
        else:
            identity = projection[2]
            token = projection[3] if projection[3] is not None else "spread"
            render_key = (document.digest, card_id, document.partial, "paged", token)
        self.prepare_section_document(identity)
        if land_bottom:
            # Fresh bottom landing: never top-align. Land the block cursor
            # on the newest block and keep the block-spread reserve so the
            # real-bottom math is valid, then pin after content applies.
            try:
                if blocks_enabled:
                    self.land_block_cursor(card)  # type: ignore[attr-defined]
            except Exception:
                pass
            try:
                if projection is not None and projection[3] is None:
                    self.enable_section_layout_reserve(include_blocks=True)  # type: ignore[attr-defined]
            except Exception:
                pass
        else:
            self._scroll_document_to_top()
        if projection is None:
            renderable: Any = Group(*card.renderables)
            digest = None if document.digest is None else f"{document.digest}:{card_id}"
        else:
            renderable = projection[0]
            digest = projection[1]
        self._apply_section_content(renderable, digest, layout=True)
        self._active_card = card_id
        self._last_render_key = render_key
        if projection is not None:
            try:
                self._block_projected = (card_id, projection[3])
            except Exception:
                pass
        if land_bottom:
            try:
                self.land_at_bottom()  # type: ignore[attr-defined]
            except Exception:
                pass
        return card_id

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

    def show_document(
        self,
        document: CardDocument,
        *,
        preferred_card: str | None,
        mode: RenderMode = RenderMode.PAGED,
        block_mode: RenderMode | None = None,
        land_bottom: bool = False,
    ) -> str | None:
        """Show ``document`` with ``preferred_card`` and ``mode``."""
        if mode is RenderMode.SPREAD:
            return self._show_document_spread(document)
        self.release_spread_hold()
        try:
            blocks_enabled = block_mode is not None and not document.partial
        except Exception:
            blocks_enabled = False
        active = resolve_active_card(
            document.card_ids, preferred_card, partial=document.partial
        )
        is_new_subject = (
            not self._subject_seen or document.subject != self._previous_subject
        )
        if blocks_enabled:
            try:
                self._reconcile_block_cursors(
                    document, new_subject=is_new_subject, enabled=True
                )
            except Exception:
                pass
        projection = None
        if blocks_enabled and active is not None:
            try:
                card = document.card(active)
            except Exception:
                card = None
            if card is not None:
                try:
                    projection = self._project_block_content(document, card, block_mode)
                except Exception:
                    projection = None
        identity: tuple[object, ...]
        render_key: tuple[object, ...]
        if projection is None:
            identity = (document.subject, active, "paged")
            render_key = (document.digest, active, document.partial, "paged")
        else:
            identity = projection[2]
            token = projection[3] if projection[3] is not None else "spread"
            render_key = (
                document.digest,
                active,
                document.partial,
                "paged",
                token,
            )
        try:
            was_pinned = bool(self.is_pinned_to_bottom)
        except Exception:
            was_pinned = False
        self.prepare_section_document(identity)
        if render_key == self._last_render_key and self._document is not None:
            self._active_card = active
            self._render_mode = RenderMode.PAGED
            if land_bottom:
                try:
                    self.land_at_bottom()  # type: ignore[attr-defined]
                except Exception:
                    pass
            return active
        # Block-spread new subjects land via the chat-log clamp after
        # render; every other paged subject starts at the top. A fresh
        # bottom landing skips every competing top reset instead.
        _block_spread_new_subject = bool(
            blocks_enabled
            and block_mode is RenderMode.SPREAD
            and active is not None
            and is_new_subject
            and not land_bottom
        )
        if is_new_subject:
            self._previous_subject = document.subject
            self._subject_seen = True
            if land_bottom:
                # Fresh landing owns the scroll: no deferred top reset.
                # Land the block cursor newest and keep the block-spread
                # reserve so the real-bottom math is valid.
                try:
                    if blocks_enabled and active is not None:
                        card_for_cursor = document.card(active)
                        if card_for_cursor is not None:
                            self.land_block_cursor(card_for_cursor)  # type: ignore[attr-defined]
                except Exception:
                    pass
                try:
                    if projection is not None and projection[3] is None:
                        self.enable_section_layout_reserve(include_blocks=True)  # type: ignore[attr-defined]
                except Exception:
                    pass
            elif not _block_spread_new_subject:
                try:
                    parent = self.parent
                    if isinstance(parent, VerticalScroll):
                        parent.scroll_to(y=0, animate=False)
                except Exception:
                    pass
        if active is None:
            renderable: Any = Text("")
        elif projection is not None:
            renderable = projection[0]
        else:
            card = document.card(active)
            if card is None:
                renderable = Text("")
            else:
                renderable = Group(*card.renderables)
        if projection is not None:
            digest = projection[1]
        else:
            digest = None if document.digest is None else f"{document.digest}:{active}"
        self._apply_section_content(renderable, digest, layout=True)
        self._document = document
        self._active_card = active
        self._render_mode = RenderMode.PAGED
        self._last_render_key = render_key
        if land_bottom and active is not None:
            if projection is not None:
                try:
                    self._block_projected = (active, projection[3])
                except Exception:
                    pass
            try:
                self.land_at_bottom()  # type: ignore[attr-defined]
            except Exception:
                pass
            return active
        if projection is not None and active is not None:
            projected = (active, projection[3])
            try:
                previous_projected = self._block_projected
            except Exception:
                previous_projected = None
            try:
                self._block_projected = projected
            except Exception:
                pass
            if was_pinned:
                # The page identity changed, which released the bottom pin;
                # restore it so a pinned follower tails the new page.
                try:
                    self.pin_to_bottom()
                except Exception:
                    pass
            elif projection[3] is None:
                # Block-spread: chat-log newest landing and following re-land
                # with the min(header, real bottom) clamp; a parked reader
                # stays put.
                try:
                    card_obj = document.card(active)
                except Exception:
                    card_obj = None
                if card_obj is not None:
                    if is_new_subject or previous_projected != projected:
                        try:
                            self.land_block_spread(card_obj)  # type: ignore[attr-defined]
                        except Exception:
                            try:
                                self._scroll_document_to_top()
                            except Exception:
                                pass
                    else:
                        try:
                            cursor = self._block_cursors.get(active)  # type: ignore[attr-defined]
                        except Exception:
                            cursor = None
                        following = bool(
                            cursor is not None and getattr(cursor, "following", False)
                        )
                        if following:
                            try:
                                self.land_block_spread(card_obj)  # type: ignore[attr-defined]
                            except Exception:
                                pass
                else:
                    try:
                        self._scroll_document_to_top()
                    except Exception:
                        pass
            elif is_new_subject or previous_projected != projected:
                self._scroll_document_to_top()
        return active

    def _show_document_spread(self, document: CardDocument) -> str | None:
        previous_active = self._active_card
        was_spread = self._render_mode is RenderMode.SPREAD
        self.prepare_section_document((document.subject, "spread"))
        try:
            accent = self._spread_accent()
        except Exception:
            accent = ""
        render_key = (document.digest, "spread", document.partial, accent)
        if render_key == self._last_render_key and self._document is not None:
            self._render_mode = RenderMode.SPREAD
            pending = self._spread_pending_card
            if pending is not None and document.card(pending) is not None:
                # Explicit card navigation is in flight; the scroll position
                # has not caught up yet, so keep the requested card instead
                # of re-deriving from the stale scroll offset.
                self._active_card = pending
                self._schedule_spread_scroll(self._spread_scroll_generation)
            else:
                active = self.spread_active_card()
                if active is not None:
                    self._active_card = active
            return self._active_card
        is_new_subject = (
            not self._subject_seen or document.subject != self._previous_subject
        )
        if is_new_subject:
            self._previous_subject = document.subject
            self._subject_seen = True
            self.release_spread_hold()
        try:
            if not document.partial:
                self._reconcile_block_cursors(
                    document, new_subject=is_new_subject, enabled=True
                )
        except Exception:
            pass
        if not document.cards:
            self.release_spread_hold()
            self._apply_section_content(Text(""), None, layout=True)
            self._document = document
            self._active_card = None
            self._render_mode = RenderMode.SPREAD
            self._last_render_key = render_key
            return None
        # A same-subject Main re-delivery re-renders under a parked reader:
        # measure their anchor-relative row before the old anchors clear.
        hold_card = (
            previous_active
            if (
                self._deck is DeckId.MAIN
                and was_spread
                and not is_new_subject
                and self._spread_pending_card is None
                and previous_active is not None
                and document.card(previous_active) is not None
            )
            else None
        )
        restore_offset = (
            self._delivery_restore_offset(hold_card) if hold_card is not None else None
        )
        parts: list[Any] = []
        for index, card in enumerate(document.cards):
            if index > 0:
                parts.append(card_separator_for(self._deck, card, accent=accent))
            parts.extend(list(card.renderables))
        digest = None if document.digest is None else f"{document.digest}:spread"
        self._apply_section_content(Group(*parts), digest, layout=True)
        self._document = document
        self._render_mode = RenderMode.SPREAD
        self._last_render_key = render_key
        # Active card is scroll-derived; default to first until scroll settles.
        if is_new_subject:
            self._active_card = document.cards[0].card_id
            self._scroll_document_to_top()
        else:
            pending = self._spread_pending_card
            if pending is not None and document.card(pending) is not None:
                # Same as above: explicit navigation wins over the stale
                # scroll offset until the deferred scroll is applied.
                self._active_card = pending
            elif previous_active in document.card_ids:
                # A same-subject document refresh (including a growing live
                # Reply) can shift card anchor rows. Keep the selected card
                # identity and hold it while the re-render's layout clamp
                # and any follow landing settle, restoring a parked reader's
                # anchor-relative row; scroll events derive a new card only
                # once the reader moves after that.
                self._active_card = previous_active
                if hold_card is not None:
                    self.hold_spread_selection(hold_card, restore_offset=restore_offset)
            else:
                derived = self.spread_active_card()
                if derived is not None:
                    self._active_card = derived
        # Honor a one-shot scroll-to-card recorded for duplicate panels.
        pending = getattr(self, "_spread_pending_card", None)
        if pending is not None and document.card(pending) is not None:
            self._schedule_spread_scroll(self._spread_scroll_generation)
        return self._active_card

    def _delivery_restore_offset(self, card_id: str) -> int | None:
        """Return the parked reader's row relative to ``card_id``'s anchor.

        ``None`` when another owner moves the scroll (bottom pin, an
        in-flight follow landing) or the old anchors were never measured.
        """
        carried = self.carried_spread_restore(card_id)
        if carried is not None:
            return carried
        try:
            if bool(self.is_pinned_to_bottom):
                return None
        except Exception:
            return None
        if self._block_spread_pending is not None:
            return None
        return self.spread_reader_offset(card_id)

    def _publish_section_layout(
        self,
        *,
        generation: int,
        width: int,
        anchors: tuple[Any, ...],
    ) -> None:
        super()._publish_section_layout(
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

    def _spread_accent(self) -> str:
        try:
            parent = self.parent
            panel = parent.parent if parent is not None else None
            resolver = getattr(panel, "_resolve_accent", None)
            if callable(resolver):
                return str(resolver(self._deck))
        except Exception:
            pass
        return "#B48EAD"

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


__all__ = ["CardDocumentView"]
