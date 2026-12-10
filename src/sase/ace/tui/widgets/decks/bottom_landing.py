"""Fresh bottom landing for the Main Reply card.

A card swap changes the section identity, which releases the bottom pin.
A fresh landing therefore arms the pin *after* the new content is applied
and resets the last-y guard so the first reapply jumps to the real bottom
instead of reading the swap as the reader scrolling away.
"""

from __future__ import annotations

from typing import Any


class CardDocumentBottomLandingMixin:
    """Fresh bottom-landing helper for card-document views."""

    if False:  # Type-checking aid; real attrs live on the view.
        _bottom_pin_last_y: int
        _bottom_pin_reapply_scheduled: bool
        _pinned_to_bottom: bool

    def land_at_bottom(self) -> None:
        """Pin to the real bottom as a fresh landing (never raises)."""
        try:
            release = getattr(self, "release_spread_hold", None)
            if callable(release):
                release()
        except Exception:
            pass
        try:
            pin = getattr(self, "pin_to_bottom", None)
            if callable(pin):
                pin()
        except Exception:
            pass
        try:
            self._bottom_pin_last_y = -1  # type: ignore[attr-defined]
        except Exception:
            pass


__all__ = ["CardDocumentBottomLandingMixin"]
