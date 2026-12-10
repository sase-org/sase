"""Bottom landing for the Main Reply card.

Landing helper symmetric with
:meth:`DeckPanelNavigationMixin.land_main_card_top`: card navigation
(``Ctrl+J`` / ``Ctrl+K``) and the ready-deck fallback re-show the Main
document through the preferred-card record, so the explicit pin arms after
that re-show instead of fighting its top reset.
"""

from __future__ import annotations

from typing import Any


class DeckPanelReplyLandingMixin:
    """Land the Main Reply card at its bottom with the pin armed."""

    _deck: Any
    _main_document: Any

    if False:  # Type-checking aid; real attrs live on DeckPanel.

        def __getattr__(self, name: str) -> Any: ...

    def land_main_reply_bottom(self) -> bool:
        """Pin the shown Main Reply card to its bottom; False when skipped."""
        try:
            from .model import DeckId, card_lands_at_bottom
        except Exception:
            return False
        try:
            if self._deck is not DeckId.MAIN:
                return False
            document = self._main_document
            if getattr(document, "partial", False):
                return False
            if bool(self.is_spread(DeckId.MAIN)):  # type: ignore[attr-defined]
                return False
            try:
                active = self.main_view.active_card_id  # type: ignore[attr-defined]
            except Exception:
                active = None
            if not card_lands_at_bottom(DeckId.MAIN, active):
                return False
            try:
                self.main_view.land_at_bottom()  # type: ignore[attr-defined]
            except Exception:
                return False
            return True
        except Exception:
            return False


__all__ = ["DeckPanelReplyLandingMixin"]
