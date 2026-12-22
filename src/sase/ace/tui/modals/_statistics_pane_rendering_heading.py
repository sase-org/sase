"""Heading line for the Statistics pane: brand, view trigger, pager, and status."""

from __future__ import annotations

from typing import TYPE_CHECKING

from rich.text import Text
from textual.widgets import Static

from sase.core.time import format_local
from sase.stats.loader import StatisticsViewData
from sase.stats.registry import STATISTICS_VIEW_BY_ID, VIEW_LABELS, VIEW_ORDER
from ._statistics_pane_rendering_shared import (
    ACCENT,
    GOLD,
    StatisticsRenderingSharedMixin,
)


class StatisticsHeadingRenderingMixin(StatisticsRenderingSharedMixin):
    """Paint the width-aware heading line and its view tooltips."""

    _PAGER_HIDE_BELOW_WIDTH = 80
    _BRAND_HIDE_BELOW_WIDTH = 68

    if TYPE_CHECKING:

        def _update_scope(self) -> None: ...

    def _brand_text(self) -> Text:
        brand = Text(no_wrap=True, overflow="ellipsis")
        brand.append("Statistics", style=f"bold {ACCENT}")
        brand.append("  ")
        brand.append("▸", style="dim")
        return brand

    def _view_trigger_text(self) -> Text:
        from sase.ace.tui.keymaps import key_display_name, split_key_alternatives
        from sase.ace.tui.keymaps.key_validation import is_unbound_key

        trigger = Text(no_wrap=True, overflow="ellipsis")
        try:
            raw = str(getattr(self._keymaps, "select_view", ""))
            primary = ""
            if not is_unbound_key(raw):
                parts = split_key_alternatives(raw)
                if parts:
                    primary = key_display_name(parts[0])
            if primary:
                trigger.append(f" {primary} ", style=f"bold reverse {ACCENT}")
                trigger.append(" ")
        except Exception:
            pass
        try:
            glyph = STATISTICS_VIEW_BY_ID[self._view].glyph
        except Exception:
            glyph = ""
        if glyph:
            trigger.append(f"{glyph} ", style=f"bold {ACCENT}")
        trigger.append(VIEW_LABELS[self._view], style="bold")
        trigger.append(" ▾", style=f"bold {ACCENT}")
        return trigger

    def _view_position_text(self) -> Text:
        try:
            index = VIEW_ORDER.index(self._view)
        except ValueError:
            index = 0
        pos = Text(no_wrap=True, overflow="ellipsis")
        pos.append(f"{index + 1}/{len(VIEW_ORDER)}", style="dim")
        return pos

    def _view_tooltip_text(self) -> str:
        try:
            openers = self._effective_key("select_view")
            jump = self._effective_key("jump_to_entry")
            cycle = self._join_bound_keys("prev_view", "next_view")
            parts: list[str] = []
            if openers:
                parts.append(f"Open: {openers}")
            if jump:
                parts.append(f"Jump: {jump}")
            if cycle:
                parts.append(f"Cycle: {cycle}")
            return " · ".join(parts) if parts else "Open the Statistics view picker"
        except Exception:
            return "Open the Statistics view picker"

    def _prev_view_tooltip_text(self) -> str:
        key = self._effective_key("prev_view")
        return f"Previous view ({key})" if key else "Previous view"

    def _next_view_tooltip_text(self) -> str:
        key = self._effective_key("next_view")
        return f"Next view ({key})" if key else "Next view"

    def _pane_width_cells(self) -> int:
        try:
            return int(self.size.width or 0)
        except Exception:
            return 0

    def _heading_available_status_width(self, width: int) -> int:
        """Return cells remaining for ``#statistics-status`` on the heading line."""
        if width <= 0:
            return 0
        show_brand = width >= self._BRAND_HIDE_BELOW_WIDTH
        show_arrows = width >= self._PAGER_HIDE_BELOW_WIDTH
        left = self._view_trigger_text().cell_len
        if show_brand:
            left += self._brand_text().cell_len + 1
        # Pager container has margin-left: 1, count has its text width, and each
        # arrow is 1 cell plus padding: 0 1 (= 3 cells each) when visible.
        left += 1 + self._view_position_text().cell_len
        if show_arrows:
            left += 6
        # Account for #statistics-status margin-left: 1.
        left += 1
        return max(0, width - left)

    def _status_text(self, *, width: int | None = None) -> Text:
        status = Text(no_wrap=True, overflow="ellipsis")
        pane_width = self._pane_width_cells() if width is None else width
        available = self._heading_available_status_width(pane_width)
        if self._loading or self._pending_load:
            status.append("refreshing…", style="dim italic")
            return status
        if self._stale_at is not None:
            stale = format_local(self._stale_at, "%H:%M:%S")
            if self._last_error:
                full_len = len(f"stale · {stale} · load failed")
                compact_len = len("stale · load failed")
                if not pane_width or available >= full_len:
                    status.append(f"stale · {stale}", style=f"italic {GOLD}")
                    status.append(" · ", style="dim")
                    status.append("load failed", style="red")
                elif available >= compact_len:
                    status.append("stale", style=f"italic {GOLD}")
                    status.append(" · ", style="dim")
                    status.append("load failed", style="red")
                else:
                    status.append("load failed", style="red")
                return status
            full_stale = f"stale · {stale}"
            if not pane_width or available >= len(full_stale):
                status.append(full_stale, style=f"italic {GOLD}")
            else:
                status.append("stale", style=f"italic {GOLD}")
            return status
        if self._last_error:
            status.append("load failed", style="red")
            return status
        result_obj: object = self._last_result
        if isinstance(result_obj, StatisticsViewData):
            if not (
                self._result_paints_view(result_obj, self._view)
                and self._painted_matches_current()
            ):
                return status
        elif self._painted_identity is not None and not self._painted_matches_current():
            return status
        generated_at = getattr(result_obj, "generated_at", None)
        if result_obj is not None and isinstance(generated_at, (int, float)):
            updated = format_local(generated_at, "%H:%M:%S")
            full_updated = f"updated {updated}"
            short_hm = format_local(generated_at, "%H:%M")
            if not pane_width or available >= len(full_updated):
                status.append(full_updated, style="dim")
            elif available >= len(updated):
                status.append(updated, style="dim")
            elif available >= len(short_hm):
                status.append(short_hm, style="dim")
        return status

    def _apply_heading_width(self, width: int | None = None) -> None:
        """Apply responsive heading visibility and status shortening without reloads."""
        effective_width = self._pane_width_cells() if width is None else width
        show_arrows = (
            not effective_width or effective_width >= self._PAGER_HIDE_BELOW_WIDTH
        )
        show_brand = (
            not effective_width or effective_width >= self._BRAND_HIDE_BELOW_WIDTH
        )
        for arrow in ("#statistics-view-prev", "#statistics-view-next"):
            try:
                self.query_one(arrow, Static).display = show_arrows
            except Exception:
                pass
        try:
            self.query_one("#statistics-brand", Static).display = show_brand
        except Exception:
            pass
        self._update_static(
            "#statistics-status",
            self._status_text(width=effective_width),
        )

    def _update_heading(self) -> None:
        self._update_static("#statistics-brand", self._brand_text())
        self._update_static("#statistics-view-trigger", self._view_trigger_text())
        self._update_static("#statistics-view-count", self._view_position_text())
        try:
            picker_tooltip = self._view_tooltip_text()
            for selector, tooltip in (
                ("#statistics-view-trigger", picker_tooltip),
                ("#statistics-view-count", picker_tooltip),
                ("#statistics-view-prev", self._prev_view_tooltip_text()),
                ("#statistics-view-next", self._next_view_tooltip_text()),
            ):
                try:
                    self.query_one(selector, Static).tooltip = tooltip
                except Exception:
                    pass
        except Exception:
            pass
        self._apply_heading_width()
        self._update_scope()


__all__ = ["StatisticsHeadingRenderingMixin"]
