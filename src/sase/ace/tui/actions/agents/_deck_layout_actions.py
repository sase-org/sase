"""Deck split layout actions for the Agents tab."""

from __future__ import annotations

from ..._app_watchers_footprint import note_scoped_key


class AgentDeckLayoutActionsMixin:
    """Actions toggling deck splits, focus and ratio."""

    current_tab: str

    def _deck_layout_detail(self) -> object | None:
        """Return the AgentDetail widget or None."""
        try:
            from ...widgets import AgentDetail

            return self.query_one("#agent-detail-panel", AgentDetail)  # type: ignore[attr-defined]
        except Exception:
            return None

    def _deck_split_active(self) -> bool:
        """Return whether a split layout is active."""
        if self.current_tab != "agents":
            return False
        try:
            from ...widgets.decks.model import DeckLayout

            detail = self._deck_layout_detail()
            if detail is None:
                return False
            return detail.deck_layout is not DeckLayout.SINGLE  # type: ignore[attr-defined]
        except Exception:
            return False

    def _refresh_deck_footer(self) -> None:
        try:
            refresh = getattr(self, "_refresh_agent_footer_bindings_only", None)
            if callable(refresh):
                refresh()
        except Exception:
            pass

    def action_toggle_deck_split_below(self) -> None:
        """Toggle a top-bottom deck split."""
        if self.current_tab != "agents":
            return
        try:
            from ...widgets.decks.model import DeckLayout

            detail = self._deck_layout_detail()
            if detail is None:
                return
            detail.toggle_deck_split(DeckLayout.TOP_BOTTOM)  # type: ignore[attr-defined]
        except Exception:
            return
        self._refresh_deck_footer()

    def action_toggle_deck_split_right(self) -> None:
        """Toggle a left-right deck split."""
        if self.current_tab != "agents":
            return
        try:
            from ...widgets.decks.model import DeckLayout

            detail = self._deck_layout_detail()
            if detail is None:
                return
            detail.toggle_deck_split(DeckLayout.LEFT_RIGHT)  # type: ignore[attr-defined]
        except Exception:
            return
        self._refresh_deck_footer()

    def action_toggle_deck_focus(self) -> None:
        """Move focus to the next deck panel."""
        if not self._deck_split_active():
            return
        try:
            detail = self._deck_layout_detail()
            if detail is None:
                return
            detail.toggle_deck_focus()  # type: ignore[attr-defined]
        except Exception:
            return
        self._refresh_deck_footer()

    def action_toggle_deck_focus_reverse(self) -> None:
        """Move focus to the previous deck panel."""
        if not self._deck_split_active():
            return
        try:
            detail = self._deck_layout_detail()
            if detail is None:
                return
            detail.toggle_deck_focus_reverse()  # type: ignore[attr-defined]
        except Exception:
            return
        self._refresh_deck_footer()

    def action_swap_deck_panel_next(self) -> None:
        """Swap the focused deck panel's session with the next panel."""
        if not self._deck_split_active():
            return
        try:
            detail = self._deck_layout_detail()
            if detail is None:
                return
            detail.swap_deck_panel(+1)  # type: ignore[attr-defined]
        except Exception:
            return
        self._refresh_deck_footer()

    def action_swap_deck_panel_prev(self) -> None:
        """Swap the focused deck panel's session with the previous panel."""
        if not self._deck_split_active():
            return
        try:
            detail = self._deck_layout_detail()
            if detail is None:
                return
            detail.swap_deck_panel(-1)  # type: ignore[attr-defined]
        except Exception:
            return
        self._refresh_deck_footer()

    def action_close_deck_panel(self) -> None:
        """Close the focused deck panel, keeping the MRU survivor."""
        if not self._deck_split_active():
            return
        try:
            detail = self._deck_layout_detail()
            if detail is None:
                return
            detail.close_deck_panel()  # type: ignore[attr-defined]
        except Exception:
            return
        self._refresh_deck_footer()

    def action_turn_deck_layout(self) -> None:
        """Transpose the deck split layout."""
        if not self._deck_split_active():
            return
        try:
            detail = self._deck_layout_detail()
            if detail is None:
                return
            detail.turn_deck_layout()  # type: ignore[attr-defined]
        except Exception:
            return
        self._refresh_deck_footer()

    def action_grow_deck_panel(self) -> None:
        """Grow the focused deck panel one ratio step."""
        if not self._deck_split_active():
            return
        try:
            detail = self._deck_layout_detail()
            if detail is None:
                return
            detail.step_deck_ratio(True)  # type: ignore[attr-defined]
        except Exception:
            return
        self._refresh_deck_footer()

    def action_shrink_deck_panel(self) -> None:
        """Shrink the focused deck panel one ratio step."""
        if not self._deck_split_active():
            return
        try:
            detail = self._deck_layout_detail()
            if detail is None:
                return
            detail.step_deck_ratio(False)  # type: ignore[attr-defined]
        except Exception:
            return
        self._refresh_deck_footer()

    def action_toggle_node_panel(self) -> None:
        """Toggle the node panel between expanded and rail without unmounting it."""
        if self.current_tab != "agents":
            return
        try:
            detail = self._deck_layout_detail()
            if detail is None:
                return
            detail.toggle_node_panel()  # type: ignore[attr-defined]
        except Exception:
            return
        self._refresh_deck_footer()

    def on_agent_info_panel_sidebar_chip_clicked(self, _message: object) -> None:
        """Expand the rail or restore the zoom from an info-row chip click."""
        if self.current_tab != "agents":
            return
        try:
            detail = self._deck_layout_detail()
            if detail is None:
                return
            # toggle_node_panel restores the zoomed snapshot exactly
            # like Z, so one call covers both the rail and zoom chips.
            is_rail = detail.is_node_rail  # type: ignore[attr-defined]
            is_zoomed = detail.is_deck_zoomed  # type: ignore[attr-defined]
            if not (is_rail or is_zoomed):
                return
            detail.toggle_node_panel()  # type: ignore[attr-defined]
        except Exception:
            return
        note_scoped_key(self, "toggle_node_panel")
        self._refresh_deck_footer()
