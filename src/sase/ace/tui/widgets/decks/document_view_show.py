"""Paged and spread document show paths for card-document views.

Show second of :mod:`sase.ace.tui.widgets.decks.document_view`: ``show_card``,
``show_document``, and the spread-document render that keeps a parked reader.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from rich.console import Group
from rich.text import Text
from textual.containers import VerticalScroll

from .main_document import CardDocument
from .model import DeckId, RenderMode, resolve_active_card
from .separators import card_separator_for

__all__ = ["CardDocumentViewShowMixin"]


class CardDocumentViewShowMixin:
    """Paged and spread show paths for one card-document view."""

    _deck: DeckId
    _document: CardDocument | None
    _active_card: str | None
    _last_render_key: tuple[object, ...] | None
    _previous_subject: object | None
    _subject_seen: bool
    _render_mode: RenderMode
    _spread_pending_card: str | None
    _spread_scroll_generation: int
    _block_projected: tuple[str, str | None] | None
    _block_spread_pending: str | None
    _block_cursors: dict[str, Any]

    if TYPE_CHECKING:

        def __getattr__(self, name: str) -> Any: ...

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
