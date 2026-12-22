"""Key-hint footer for the Statistics pane."""

from __future__ import annotations

from rich.text import Text

from ._statistics_pane_rendering_shared import (
    ACCENT,
    CYAN,
    StatisticsRenderingSharedMixin,
)


class StatisticsHintsRenderingMixin(StatisticsRenderingSharedMixin):
    """Paint the effective key hints for the selected Statistics view."""

    @staticmethod
    def _append_hint(
        hints: Text,
        key: str,
        description: str,
        *,
        key_style: str = "",
        desc_style: str = "",
    ) -> None:
        if not key:
            return
        if hints.plain:
            hints.append("   ")
        hints.append(key, style=key_style)
        hints.append(f" {description}", style=desc_style)

    def _hints_text(self) -> Text:
        hints = Text(justify="center")
        view_keys = self._effective_key("select_view")
        cycle_keys = self._join_bound_keys("prev_view", "next_view")
        accent_bold = f"bold {ACCENT}"
        if self._view == "footprint":
            self._append_hint(
                hints,
                view_keys,
                "view",
                key_style=accent_bold,
                desc_style=accent_bold,
            )
            self._append_hint(
                hints,
                cycle_keys,
                "cycle",
                key_style=accent_bold,
                desc_style=accent_bold,
            )
            self._append_hint(
                hints,
                self._effective_key("cycle_range"),
                "range",
                key_style=accent_bold,
                desc_style=accent_bold,
            )
            self._append_hint(
                hints,
                self._effective_key("cycle_group"),
                "lens",
                key_style=accent_bold,
                desc_style=accent_bold,
            )
            self._append_hint(
                hints,
                self._effective_key("cycle_actor"),
                "actor",
                key_style=accent_bold,
                desc_style=accent_bold,
            )
            self._append_hint(
                hints,
                self._join_bound_keys("prev_row", "next_row", sep="/"),
                "rows",
                key_style=accent_bold,
                desc_style=accent_bold,
            )
            if self._footprint_area is None and self._footprint_lens == "map":
                self._append_hint(hints, self._effective_key("open_row"), "area")
            elif self._footprint_area is not None:
                self._append_hint(hints, self._effective_key("drill_up"), "map")
            self._append_hint(hints, self._effective_key("find_feature"), "find")
            self._append_hint(
                hints,
                self._effective_key("copy_feature_id"),
                "copy id",
            )
            self._append_hint(hints, self._effective_key("refresh"), "refresh")
            self._append_hint(hints, self._effective_key("help"), "help")
            return hints
        if self._view == "usage":
            self._append_hint(
                hints,
                view_keys,
                "view",
                key_style=accent_bold,
                desc_style=accent_bold,
            )
            self._append_hint(
                hints,
                cycle_keys,
                "cycle",
                key_style=accent_bold,
                desc_style=accent_bold,
            )
            self._append_hint(
                hints,
                self._effective_key("cycle_range"),
                "range",
                key_style=accent_bold,
                desc_style=accent_bold,
            )
            if self._usage_drilldown_provider is None:
                self._append_hint(
                    hints,
                    self._effective_key("cycle_group"),
                    "lens",
                    key_style=accent_bold,
                    desc_style=accent_bold,
                )
                self._append_hint(hints, "j/k", "rows", key_style=accent_bold)
                self._append_hint(
                    hints,
                    self._effective_key("open_row"),
                    "drilldown",
                    key_style=accent_bold,
                )
            else:
                self._append_hint(hints, "j/k", "windows", key_style=accent_bold)
                self._append_hint(
                    hints,
                    self._effective_key("drill_up"),
                    "overview",
                    key_style=accent_bold,
                )
            self._append_hint(hints, self._effective_key("refresh"), "refresh")
            self._append_hint(hints, self._effective_key("help"), "help")
            return hints
        self._append_hint(
            hints,
            view_keys,
            "view",
            key_style=accent_bold,
            desc_style=accent_bold,
        )
        self._append_hint(
            hints,
            cycle_keys,
            "cycle",
            key_style=accent_bold,
            desc_style=accent_bold,
        )
        for action, description, color in (
            ("custom_range", "custom range", CYAN),
            ("scroll_down", "scroll", ACCENT),
            ("refresh", "refresh", ACCENT),
            ("help", "help", ACCENT),
        ):
            key = (
                self._effective_scroll_keys()
                if action == "scroll_down"
                else self._effective_key(action)
            )
            self._append_hint(hints, key, description, key_style=f"bold {color}")
        if self._view == "macros":
            self._append_hint(
                hints,
                self._effective_key("focus_macro"),
                "focus",
                key_style=accent_bold,
            )
        return hints

    def _effective_scroll_keys(self) -> str:
        """Combine the effective half-page keys without wasting footer width."""
        down = self._effective_key("scroll_down")
        up = self._effective_key("scroll_up")
        if not down or not up:
            return down or up
        prefix = "Ctrl+"
        if down.startswith(prefix) and up.startswith(prefix):
            return f"{down}/{up.removeprefix(prefix)}"
        return f"{down}/{up}"

    def _update_hints(self) -> None:
        self._update_static("#statistics-hints", self._hints_text())


__all__ = ["StatisticsHintsRenderingMixin"]
