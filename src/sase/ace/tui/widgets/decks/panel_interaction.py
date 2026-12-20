"""Scroll tracking, view accessors, search overlay and resize for ``DeckPanel``.

Extracted from ``panel.py`` so the panel shell stays under the line-count
gate. All cross-mixin collaborators are reached through ``self``; this module
imports only public names and never a ``_``-prefixed symbol.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from textual.containers import VerticalScroll
from textual.widgets import Static

from ..file_panel import AgentFilePanel
from ..llm_calls_panel import AgentLLMCallsPanel
from .availability import DeckAvailability
from .card_documents import CARD_DOCUMENT_DECKS
from .files_spread import FilesSpreadView
from .main_document import MainDeckDocument
from .main_view import MainDeckView
from .model import DeckId


class DeckPanelInteractionMixin:
    """Scroll, search, resize and deck-message handlers for a deck panel."""

    _panel_index: int
    _deck: DeckId
    _availability: dict[DeckId, DeckAvailability]
    _main_document: MainDeckDocument
    _main_active_card: str | None
    _file_index: int
    _file_source_label: str | None
    _resize_decision_pending: bool

    if TYPE_CHECKING:

        def __getattr__(self, name: str) -> Any: ...

    def _watch_deck_scrolls(self) -> None:
        for deck in CARD_DOCUMENT_DECKS:
            try:
                self._watch_document_scroll(deck)  # type: ignore[attr-defined]
            except Exception:
                pass
        try:
            files_scroll = self.query_one(
                f"#agent-deck-panel-{self._panel_index}-files-scroll",
                VerticalScroll,
            )
            self.watch(files_scroll, "scroll_y", self._on_files_scroll_y, init=False)
            self.watch(
                files_scroll,
                "virtual_size",
                self._on_files_scroll_extent,  # type: ignore[attr-defined]
                init=False,
            )
        except Exception:
            pass

    def _on_main_scroll_y(self, _old: float, _new: float) -> None:
        if self._deck is not DeckId.MAIN:
            return
        spread = False
        try:
            spread = bool(self.is_spread(DeckId.MAIN))
        except Exception:
            spread = False
        if spread:
            try:
                pending = getattr(self.main_view, "_spread_pending_card", None)
            except Exception:
                pending = None
            if pending is not None:
                # Keep the requested card until layout proves the scroll.
                if pending != self._main_active_card:
                    self._main_active_card = pending
                    try:
                        self.refresh_chrome()
                    except Exception:
                        pass
                return
            try:
                held = getattr(self.main_view, "delivery_hold_card", None)
            except Exception:
                held = None
            if held is not None:
                # A background re-delivery owns this scroll (its layout
                # clamp, follow landing or anchor restore), so it is not a
                # card choice: keep the held card until layout settles.
                if held != self._main_active_card:
                    self._main_active_card = held
                    try:
                        self.refresh_chrome()
                    except Exception:
                        pass
                else:
                    try:
                        self._refresh_chrome_if_scope_changed()  # type: ignore[attr-defined]
                    except Exception:
                        pass
                return
            try:
                derived = self._main_spread_active()
            except Exception:
                derived = None
            if derived is not None and derived != self._main_active_card:
                # The here-card changed, so the scope key moved: refresh.
                self._main_active_card = derived
                try:
                    # Keep the view's selection in step with the reader so a
                    # later re-delivery preserves this card, not a stale one.
                    self.main_view.adopt_spread_active(derived)
                except Exception:
                    pass
                try:
                    self.refresh_chrome()
                except Exception:
                    pass
            else:
                # Same here-card: refresh only when later cards slide fully
                # into view (or out of it) without any active-card change.
                try:
                    self._refresh_chrome_if_scope_changed()  # type: ignore[attr-defined]
                except Exception:
                    pass
        else:
            # Paged Main: the only scroll-driven chrome is the at-bottom
            # flip of the continuation cue.
            try:
                self._refresh_chrome_if_scope_changed()  # type: ignore[attr-defined]
            except Exception:
                pass
        # Scroll-derived block cursor for spread renderings (O(blocks) over
        # cached anchors; content growth does not move scroll_y, so streaming
        # never silently flips following).
        try:
            self._sync_spread_block_cursor_from_scroll()
        except Exception:
            pass

    def on_mouse_scroll_down(self, _event: Any) -> None:
        """Treat an unheld Main-pane wheel scroll as explicit navigation."""
        self._clear_main_context_landing_after_mouse_scroll()  # type: ignore[attr-defined]

    def on_mouse_scroll_up(self, _event: Any) -> None:
        """Treat an unheld Main-pane wheel scroll as explicit navigation."""
        self._clear_main_context_landing_after_mouse_scroll()  # type: ignore[attr-defined]

    def _clear_main_context_landing_after_mouse_scroll(self) -> None:
        """Clear a transient landing only when the Main pane owns the scroll."""
        if self._deck is not DeckId.MAIN:
            return
        try:
            if self.main_view.delivery_hold_card is not None:
                return
        except Exception:
            pass
        try:
            pane_id = self._panel_index
            node = getattr(self, "parent", None)
            for _ in range(5):
                if node is None:
                    return
                clear = getattr(node, "_clear_main_context_landing_for_pane", None)
                if callable(clear):
                    clear(pane_id)
                    return
                node = getattr(node, "parent", None)
        except Exception:
            return

    def spread_hold_released(self, deck: DeckId | None) -> None:
        """Re-derive the here-card when the reader scrolled during a hold."""
        if deck is DeckId.MAIN:
            self._on_main_scroll_y(0.0, 0.0)

    def _sync_spread_block_cursor_from_scroll(self) -> None:
        """Recompute the spread block cursor from the scroll position."""
        try:
            self.sync_document_spread_block_cursor(DeckId.MAIN)  # type: ignore[attr-defined]
        except Exception:
            pass

    def _on_files_scroll_y(self, _old: float, _new: float) -> None:
        if self._deck is not DeckId.FILES:
            return
        try:
            spread = bool(self.is_spread(DeckId.FILES))
        except Exception:
            spread = False
        if not spread:
            # Paged Files: the only scroll-driven chrome is the at-bottom
            # flip of the continuation cue.
            try:
                self._refresh_chrome_if_scope_changed()  # type: ignore[attr-defined]
            except Exception:
                pass
            return
        try:
            pending = getattr(self, "_files_pending_scroll_index", None)
        except Exception:
            pending = None
        if pending is not None:
            # Explicit Ctrl-J navigation is in flight; the scroll offset has
            # not caught up yet, so keep the requested page instead of
            # re-deriving from a transient scroll position.
            try:
                pending_index = int(pending)
            except Exception:
                pending_index = None
            if pending_index is not None:
                try:
                    file_view = self.file_view
                    current = int(getattr(file_view, "_current_file_index", 0))
                    if current != pending_index:
                        try:
                            file_view.set_current_index_silent(pending_index)
                        except Exception:
                            pass
                        self._file_index = pending_index
                    try:
                        self._file_source_label = file_view.current_source_label()
                    except Exception:
                        pass
                    try:
                        self.refresh_chrome()
                    except Exception:
                        pass
                except Exception:
                    pass
                return
        try:
            index = self._files_spread_active_index()
            file_view = self.file_view
            current = int(getattr(file_view, "_current_file_index", 0))
            if index != current:
                try:
                    file_view.set_current_index_silent(index)
                except Exception:
                    pass
                self._file_index = index
                try:
                    self._file_source_label = file_view.current_source_label()
                except Exception:
                    pass
                try:
                    self.refresh_chrome()
                except Exception:
                    pass
            else:
                # Same page: refresh only when the scope key moves.
                try:
                    self._refresh_chrome_if_scope_changed()  # type: ignore[attr-defined]
                except Exception:
                    pass
        except Exception:
            pass

    @property
    def main_view(self) -> MainDeckView:
        """Return the Main deck view."""
        return self.query_one(MainDeckView)

    @property
    def file_view(self) -> AgentFilePanel:
        """Return the Files deck view."""
        return self.query_one(AgentFilePanel)

    @property
    def files_spread_view(self) -> FilesSpreadView:
        """Return the Files spread view."""
        return self.query_one(FilesSpreadView)

    @property
    def tools_view(self) -> AgentLLMCallsPanel:
        """Return the Tools LLM Calls card view."""
        return self.query_one(AgentLLMCallsPanel)

    @property
    def tool_runs_view(self) -> Any:
        """Return the Tools ``⚒ Runs`` card view."""
        from .tool_runs.view import ToolRunsDeckView

        return self.query_one(ToolRunsDeckView)

    @property
    def final_view(self) -> Any:
        """Return the FINAL deck view."""
        from .final.view import FinalDeckView

        return self.query_one(FinalDeckView)

    @property
    def record_view(self) -> Any:
        """Return the RECORD deck view."""
        from .record.view import RecordDeckView

        return self.query_one(RecordDeckView)

    def active_main_card(self) -> str | None:
        """Return the active Main card id without reaching into privates."""
        try:
            return self.main_view.active_card_id
        except Exception:
            pass
        try:
            return self._main_active_card
        except Exception:
            return None

    def active_deck_card(self) -> str | None:
        """Return the shown deck's active card id (block navigation owner)."""
        try:
            from .model import DeckId

            if self._deck is DeckId.MAIN:  # type: ignore[attr-defined]
                return self.active_main_card()
            return self.active_document_card(self._deck)  # type: ignore[attr-defined]
        except Exception:
            pass
        try:
            return self.active_main_card()
        except Exception:
            return None

    def active_scroll(self) -> VerticalScroll:
        """Return the displayed scroll container."""
        return self.query_one(
            f"#agent-deck-panel-{self._panel_index}-{self._deck.value}-scroll",
            VerticalScroll,
        )

    def search_scroll(self) -> VerticalScroll:
        """Return the per-panel search overlay scroll."""
        return self.query_one(
            f"#agent-deck-panel-{self._panel_index}-search-scroll",
            VerticalScroll,
        )

    def search_panel(self) -> Static:
        """Return the per-panel search overlay content widget."""
        return self.query_one(
            f"#agent-deck-panel-{self._panel_index}-search-scroll .deck-search-panel",
            Static,
        )

    def search_command(self) -> Static:
        """Return the per-panel search command line widget."""
        return self.query_one(".deck-search-command", Static)

    def show_search_overlay(self) -> None:
        """Hide the active deck scroll and show the search overlay."""
        try:
            self.active_scroll().remove_class("-shown")
        except Exception:
            pass
        try:
            self.query_one(".deck-empty-state", Static).remove_class("-shown")
        except Exception:
            pass
        try:
            self.search_scroll().add_class("-shown")
        except Exception:
            pass
        try:
            self.search_panel().add_class("-shown")
            self.search_command().add_class("-shown")
        except Exception:
            pass
        try:
            self._sync_block_rail()  # type: ignore[attr-defined]
        except Exception:
            pass

    def hide_search_overlay(self) -> None:
        """Hide the overlay and restore the active deck scroll."""
        try:
            self.search_scroll().remove_class("-shown")
        except Exception:
            pass
        try:
            self.search_panel().update("")
            self.search_panel().remove_class("-shown")
        except Exception:
            pass
        try:
            command = self.search_command()
            command.update("")
            command.border_title = ""
            command.border_subtitle = ""
            command.remove_class("-shown")
        except Exception:
            pass
        try:
            self.set_deck(self._deck)
        except Exception:
            pass

    def set_availability(self, availability: dict[DeckId, DeckAvailability]) -> None:
        """Store availability probes and refresh chrome."""
        self._availability = dict(availability)
        if self._deck is not DeckId.MAIN:
            self.set_deck(self._deck)
        else:
            self.refresh_chrome()

    def on_resize(self, event: object) -> None:
        """Recompute the title tier on resize and re-decide spread modes."""
        try:
            super().on_resize(event)  # type: ignore[misc]
        except Exception:
            pass
        self.refresh_chrome()
        if self._deck is DeckId.FILES:
            try:
                self.file_view.rerender_for_viewport()
            except Exception:
                pass
        if not self._resize_decision_pending:
            self._resize_decision_pending = True
            try:
                self.call_after_refresh(self._handle_resize_decision)
            except Exception:
                self._resize_decision_pending = False

    def _handle_resize_decision(self) -> None:
        self._resize_decision_pending = False
        try:
            if self._deck is DeckId.MAIN:
                self._refresh_main_mode_for_shown()
        except Exception:
            pass
        try:
            if self._deck is DeckId.MAIN:
                self._sync_block_rail()  # type: ignore[attr-defined]
        except Exception:
            pass
        try:
            if self._deck is DeckId.FILES:
                self._refresh_files_mode_for_shown()
        except Exception:
            pass


__all__ = ["DeckPanelInteractionMixin"]
