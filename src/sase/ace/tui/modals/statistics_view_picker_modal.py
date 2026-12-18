"""Searchable, self-contained picker for Statistics views."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, cast

from rich.cells import cell_len
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal
from textual.geometry import Size
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from sase.ace.tui.widgets._completion_match_highlight import append_highlighted
from sase.stats.registry import (
    STATISTICS_VIEW_SPECS,
    StatisticsView,
    StatisticsViewSpec,
)

from .base import FilterInput
from .statistics_view_picker_model import (
    STATISTICS_VIEW_DIGIT_MAP,
    StatisticsViewPickerEntry,
    search_statistics_views,
)


_DIGITS = tuple("0123456789")
_ORDERED_KEYS = frozenset(
    {"up", "down", "ctrl+p", "ctrl+n", "tab", "shift+tab", "enter", "escape"}
)
_MATCH_STYLE = "bold #FFD700"


class _StatisticsViewPickerOptionList(OptionList):
    """OptionList with silent programmatic highlights and click support."""

    can_focus = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._programmatic_highlight = False

    def set_highlighted(self, index: int | None) -> None:
        self._programmatic_highlight = True
        try:
            self.highlighted = index
        finally:
            self._programmatic_highlight = False
        if index is not None:
            self.scroll_to_highlight()

    def watch_highlighted(self, highlighted: int | None) -> None:
        if self._programmatic_highlight:
            return
        super().watch_highlighted(highlighted)


class _StatisticsViewPickerInput(FilterInput):
    """Filter input that yields ordered shortcuts only when it is truly empty."""

    def check_consume_key(self, key: str, character: str | None) -> bool:
        modal = self.screen
        if isinstance(modal, StatisticsViewPickerModal):
            if key in _DIGITS:
                if self.value == "" and self.message_queue_size == 0:
                    return False
                return True
            if key in _ORDERED_KEYS or key == "backspace":
                return True
        return super().check_consume_key(key, character)

    async def _on_key(self, event: events.Key) -> None:
        modal = self.screen
        if isinstance(modal, StatisticsViewPickerModal) and modal._handle_ordered_key(
            self, event
        ):
            return
        await super()._on_key(event)


class StatisticsViewPickerModal(ModalScreen[StatisticsView | None]):
    """Synchronous Statistics view search, navigation, and selection modal."""

    BINDINGS = [
        *(
            Binding(digit, f"select_digit('{digit}')", priority=True, show=False)
            for digit in _DIGITS
        ),
    ]

    def __init__(
        self,
        *,
        current_view: str | None = None,
        previous_view: str | None = None,
        recent_views: Sequence[str] = (),
        initial_query: str = "",
        catalog: Sequence[StatisticsViewSpec] = STATISTICS_VIEW_SPECS,
        digit_by_view: Mapping[str, str] = STATISTICS_VIEW_DIGIT_MAP,
        repeat_key: str | None = "'",
    ) -> None:
        super().__init__()
        self._catalog = tuple(catalog)
        self._spec_by_id = {str(spec.id): spec for spec in self._catalog}
        self._current_view = current_view
        self._previous_view = previous_view
        self._recent_views = tuple(recent_views)
        self._initial_query = initial_query
        self._digit_by_view = dict(digit_by_view)
        self._view_by_digit = {
            digit: view_id for view_id, digit in digit_by_view.items()
        }
        self._repeat_key = self._normalize_repeat_key(repeat_key)
        self._results = search_statistics_views(
            initial_query,
            catalog=self._catalog,
            current_view=current_view,
            previous_view=previous_view,
            recent_views=self._recent_views,
            digit_by_view=self._digit_by_view,
        )
        self._query_snapshot = initial_query
        self._selected_option_id = self._results.initial_option_id
        self._options_by_id: dict[str, Option] = {}
        self._dismissed = False
        self._dismiss_result: StatisticsView | None = None
        self._show_descriptions = True
        self._short_layout = False
        self._container_width = 84

    def compose(self) -> ComposeResult:
        with Container(id="statistics-view-picker-container"):
            yield Static("✦ Statistics Views ✦", id="statistics-view-picker-title")
            with Horizontal(id="statistics-view-picker-query-row"):
                yield _StatisticsViewPickerInput(
                    value=self._initial_query,
                    placeholder="Filter views or metrics…",
                    id="statistics-view-picker-filter",
                )
                yield Static("0 / 0", id="statistics-view-picker-count")
            yield _StatisticsViewPickerOptionList(
                id="statistics-view-picker-list",
            )
            yield Static("", id="statistics-view-picker-legend")

    def on_mount(self) -> None:
        self._update_responsive_layout()
        self._render_entries()
        self._update_counter()
        self._update_legend()
        filter_input = self.query_one(
            "#statistics-view-picker-filter", _StatisticsViewPickerInput
        )
        try:
            self.set_focus(filter_input)
        except Exception:
            filter_input.focus()

    def on_resize(self, event: events.Resize) -> None:
        self._update_responsive_layout(event.size.width, event.size.height)

    def on_input_changed(self, event: _StatisticsViewPickerInput.Changed) -> None:
        if event.input.id != "statistics-view-picker-filter":
            return
        input_widget = self.query_one(
            "#statistics-view-picker-filter", _StatisticsViewPickerInput
        )
        live_query = input_widget.value
        if event.value != live_query or live_query == self._query_snapshot:
            return
        self._apply_query(live_query)

    def on_input_submitted(self, event: _StatisticsViewPickerInput.Submitted) -> None:
        if event.input.id == "statistics-view-picker-filter":
            self.action_accept()

    def on_option_list_option_selected(
        self,
        event: _StatisticsViewPickerOptionList.OptionSelected,
    ) -> None:
        if self._dismissed:
            return
        if event.option_list.id == "statistics-view-picker-list":
            self._reconcile_live_query()
            self._accept_option(event.option)

    def on_click(self, event: events.Click) -> None:
        if self._dismissed:
            return
        if event.widget is self:
            self.action_cancel()

    def action_cancel(self) -> None:
        if self._dismissed:
            return
        self._dismiss_once(None)

    def action_accept(self) -> None:
        if self._dismissed:
            return
        self._reconcile_live_query()
        option = self._options_by_id.get(self._selected_option_id or "")
        if option is not None:
            self._accept_option(option)

    def action_move_next(self) -> None:
        if self._dismissed:
            return
        self._reconcile_live_query()
        self._move_selection(1)

    def action_move_previous(self) -> None:
        if self._dismissed:
            return
        self._reconcile_live_query()
        self._move_selection(-1)

    def action_select_digit(self, digit: str) -> None:
        if self._dismissed:
            return
        input_widget = self.query_one(
            "#statistics-view-picker-filter", _StatisticsViewPickerInput
        )
        if input_widget.value != "" or input_widget.message_queue_size:
            return
        self._select_digit(digit)

    def _select_digit(self, digit: str) -> None:
        target_id = self._view_by_digit.get(digit)
        if target_id is not None:
            self._accept_target(target_id)

    def _handle_ordered_key(
        self,
        input_widget: _StatisticsViewPickerInput,
        event: events.Key,
    ) -> bool:
        if self._dismissed:
            event.prevent_default()
            event.stop()
            return True
        if event.key == "backspace":
            event.prevent_default()
            event.stop()
            input_widget.action_delete_left()
            return True
        if event.key in _ORDERED_KEYS:
            event.prevent_default()
            event.stop()
            if event.key == "escape":
                self.action_cancel()
            elif event.key == "enter":
                self.action_accept()
            elif event.key in {"up", "ctrl+p", "shift+tab"}:
                self.action_move_previous()
            else:
                self.action_move_next()
            return True

        digit = event.key if event.key in _DIGITS else None
        if digit is not None and input_widget.value == "":
            event.prevent_default()
            event.stop()
            self._select_digit(digit)
            return True

        if (
            self._repeat_key is not None
            and event.character == self._repeat_key
            and input_widget.value == ""
        ):
            event.prevent_default()
            event.stop()
            target_id = self._valid_previous_view()
            if target_id is None:
                self.action_cancel()
            else:
                self._accept_target(target_id)
            return True
        return False

    def _reconcile_live_query(self) -> None:
        input_widget = self.query_one(
            "#statistics-view-picker-filter", _StatisticsViewPickerInput
        )
        if input_widget.value != self._query_snapshot:
            self._apply_query(input_widget.value)

    def _apply_query(self, query: str) -> None:
        self._query_snapshot = query
        self._results = search_statistics_views(
            query,
            catalog=self._catalog,
            current_view=self._current_view,
            previous_view=self._previous_view,
            recent_views=self._recent_views,
            digit_by_view=self._digit_by_view,
        )
        self._selected_option_id = self._results.initial_option_id
        self._render_entries()
        self._update_counter()
        self._update_legend()
        filter_input = self.query_one(
            "#statistics-view-picker-filter", _StatisticsViewPickerInput
        )
        try:
            self.set_focus(filter_input)
        except Exception:
            filter_input.focus()

    def _render_entries(self) -> None:
        option_list = self.query_one(
            "#statistics-view-picker-list", _StatisticsViewPickerOptionList
        )
        self._options_by_id = {}
        option_list._programmatic_highlight = True
        try:
            option_list.clear_options()
            if self._results.entries:
                for entry in self._results.entries:
                    option = Option(
                        self._entry_text(
                            entry,
                            selected=(entry.option_id == self._selected_option_id),
                        ),
                        id=entry.option_id,
                        disabled=entry.divider,
                    )
                    self._options_by_id[entry.option_id] = option
                    option_list.add_option(option)
            else:
                option = Option(
                    self._empty_text(self._query_snapshot),
                    id="no-matches",
                    disabled=True,
                )
                self._options_by_id[option.id or "no-matches"] = option
                option_list.add_option(option)

            highlighted = self._index_for_option(self._selected_option_id)
            option_list.highlighted = highlighted
        finally:
            option_list._programmatic_highlight = False
        if option_list.highlighted is not None:
            option_list.scroll_to_highlight()

    def _entry_text(
        self,
        entry: StatisticsViewPickerEntry,
        *,
        selected: bool = False,
    ) -> Text:
        text = Text(no_wrap=True, overflow="ellipsis")
        if entry.divider:
            text.append("  ┄────────────────────────────", style="dim")
            return text

        if selected:
            text.append("▌ ", style="bold #FF87D7")
        else:
            text.append("  ")
        if not self._query_snapshot:
            if entry.is_return:
                text.append("↩ ", style="bold #FF87D7")
            else:
                text.append(
                    f"{entry.shortcut or ' '} ",
                    style="bold #FF87D7" if entry.shortcut else "dim",
                )
        text.append(entry.glyph, style="bold #FF87D7")
        text.append(" ")
        append_highlighted(
            text,
            entry.label,
            entry.label_runs,
            base_style="bold",
            match_style=_MATCH_STYLE,
        )
        if entry.is_current:
            text.append("  ●", style="bold #FF87D7")
        if entry.matched_term is not None:
            text.append(f"  · {entry.matched_term}", style="dim")
        elif self._show_descriptions and entry.description:
            text.append(f"  {entry.description}", style="dim")
        return text

    @staticmethod
    def _empty_text(query: str) -> Text:
        text = Text(no_wrap=True, overflow="ellipsis")
        text.append("No matches for ", style="dim")
        text.append(query, style="bold")
        text.append(" · Backspace edit · Esc cancel", style="dim")
        return text

    def _index_for_option(self, option_id: str | None) -> int | None:
        if option_id is None:
            return None
        for index, entry in enumerate(self._results.entries):
            if entry.option_id == option_id and not entry.divider:
                return index
        return None

    def _move_selection(self, direction: int) -> None:
        entries = self._results.entries
        selectable_indices = [
            index for index, entry in enumerate(entries) if not entry.divider
        ]
        if not selectable_indices:
            return
        current_index = self._index_for_option(self._selected_option_id)
        if current_index not in selectable_indices:
            next_index = selectable_indices[0 if direction > 0 else -1]
        else:
            position = selectable_indices.index(current_index)
            next_index = selectable_indices[
                (position + direction) % len(selectable_indices)
            ]
        self._selected_option_id = entries[next_index].option_id
        option_list = self.query_one(
            "#statistics-view-picker-list", _StatisticsViewPickerOptionList
        )
        if (
            current_index is not None
            and current_index != next_index
            and 0 <= current_index < len(entries)
        ):
            prev_entry = entries[current_index]
            if prev_entry.option_id in self._options_by_id:
                option_list.replace_option_prompt(
                    prev_entry.option_id,
                    self._entry_text(prev_entry, selected=False),
                )
        next_entry = entries[next_index]
        if next_entry.option_id in self._options_by_id:
            option_list.replace_option_prompt(
                next_entry.option_id,
                self._entry_text(next_entry, selected=True),
            )
        option_list.set_highlighted(next_index)
        filter_input = self.query_one(
            "#statistics-view-picker-filter", _StatisticsViewPickerInput
        )
        try:
            self.set_focus(filter_input)
        except Exception:
            filter_input.focus()

    def _accept_option(self, option: Option) -> None:
        option_id = option.id
        if option_id is None or self._options_by_id.get(option_id) is not option:
            return
        entry = next(
            (
                candidate
                for candidate in self._results.entries
                if candidate.option_id == option_id
            ),
            None,
        )
        if entry is None or entry.divider or entry.target_id is None:
            return
        self._accept_target(entry.target_id)

    def _accept_target(self, target_id: str) -> None:
        if target_id not in self._spec_by_id:
            return
        self._dismiss_once(cast(StatisticsView, target_id))

    def _valid_previous_view(self) -> str | None:
        previous = self._previous_view
        if (
            previous is None
            or previous == self._current_view
            or previous not in self._spec_by_id
        ):
            return None
        return previous

    def _dismiss_once(self, result: StatisticsView | None) -> None:
        if self._dismissed:
            return
        self._dismissed = True
        self._dismiss_result = result
        self.dismiss(result)

    def _update_responsive_layout(
        self,
        width: int | None = None,
        height: int | None = None,
    ) -> None:
        screen_width = self.size.width if width is None else width
        screen_height = self.size.height if height is None else height
        self._short_layout = screen_height <= 19
        padding_top = (
            0 if self._short_layout else min(4, max(1, (screen_height - 19) // 2))
        )
        self.styles.padding = (padding_top, 0, 0, 0)
        self.set_class(self._short_layout, "-short")
        container_width = max(1, min(84, int(screen_width * 0.92)))
        self._container_width = container_width
        self._show_descriptions = container_width >= 72
        if self.is_mounted:
            container = self.query_one("#statistics-view-picker-container", Container)
            title = self.query_one("#statistics-view-picker-title", Static)
            query_row = self.query_one("#statistics-view-picker-query-row", Horizontal)
            option_list = self.query_one(
                "#statistics-view-picker-list", _StatisticsViewPickerOptionList
            )
            legend = self.query_one("#statistics-view-picker-legend", Static)
            legend.set_class(self._short_layout, "-short")
            avail_screen_h = max(1, screen_height - padding_top)
            viewport = Size(screen_width, avail_screen_h)
            has_css = container.styles.gutter.width > 0
            if container.styles.max_height is not None:
                container_cap_h = int(
                    container.styles.max_height.resolve(viewport, viewport)
                )
            else:
                container_cap_h = int(
                    avail_screen_h * (0.94 if self._short_layout else 0.92)
                )
            legend_budget_h = self._update_legend(
                screen_size=viewport,
                has_css=has_css,
            )
            if has_css:
                fixed_chrome_h = (
                    container.styles.gutter.height
                    + 1
                    + title.styles.margin.height
                    + 3
                    + query_row.styles.margin.height
                    + legend_budget_h
                )
            else:
                fixed_chrome_h = 7 if self._short_layout else 14
            max_list_height = container_cap_h - fixed_chrome_h
            option_list.styles.max_height = max(1, min(21, max_list_height))
            self._render_entries()

    def _update_counter(self) -> None:
        self.query_one("#statistics-view-picker-count", Static).update(
            f"{self._results.matched_count} / {self._results.total_count}"
        )

    def _update_legend(
        self,
        *,
        screen_size: Size | None = None,
        has_css: bool | None = None,
    ) -> int:
        if not self.is_mounted:
            return 1 if self._short_layout else 4
        container = self.query_one("#statistics-view-picker-container", Container)
        legend = self.query_one("#statistics-view-picker-legend", Static)
        legend.set_class(self._short_layout, "-short")
        styled = (container.styles.gutter.width > 0) if has_css is None else has_css
        if styled:
            cont_inner_w = max(1, self._container_width - container.styles.gutter.width)
            legend_h_gutter = legend.styles.gutter.width
            legend_v_gutter = legend.styles.gutter.height
            legend_v_margin = legend.styles.margin.height
            size = screen_size or Size(self._container_width, max(1, self.size.height))
            if legend.styles.max_height is not None:
                legend_cap_h = int(legend.styles.max_height.resolve(size, size))
            else:
                legend_cap_h = 1 if self._short_layout else 3
        else:
            cont_inner_w = max(1, self._container_width - 6)
            legend_h_gutter = 0 if self._short_layout else 4
            legend_v_gutter = 0 if self._short_layout else 2
            legend_v_margin = 0 if self._short_layout else 1
            legend_cap_h = 1 if self._short_layout else 3
        avail_w = max(1, cont_inner_w - legend_h_gutter)
        avail_lines = max(1, legend_cap_h - legend_v_gutter)

        shortcuts = tuple(dict.fromkeys(self._digit_by_view.values()))
        jump_hint = (
            f"{shortcuts[0]}–{shortcuts[-1]} jump"
            if shortcuts and not self._query_snapshot
            else ""
        )
        candidates = (
            (
                "Type to filter",
                jump_hint,
                "↑↓ / ^P / ^N / Tab move",
                "Enter select",
                "Esc cancel",
            ),
            (
                "Type to filter",
                jump_hint,
                "↑↓ / Tab move",
                "Enter select",
                "Esc cancel",
            ),
            ("Type to filter", jump_hint, "↑↓ move", "Enter select", "Esc cancel"),
            ("Type", jump_hint, "↑↓ move", "Enter select", "Esc cancel"),
            ("Type", jump_hint, "↑↓ move", "Enter", "Esc cancel"),
            (jump_hint, "↑↓", "Enter", "Esc cancel"),
            ("↑↓", "Enter", "Esc cancel"),
            ("Enter select", "Esc cancel"),
            ("Esc cancel",),
            ("Esc",),
        )
        chosen = "Esc"
        for parts in candidates:
            candidate = " · ".join(part for part in parts if part)
            if not candidate:
                continue
            wrapped_lines = Text(candidate).wrap(
                self.app.console, avail_w, no_wrap=False
            )
            if len(wrapped_lines) <= avail_lines and all(
                cell_len(line.plain) <= avail_w for line in wrapped_lines
            ):
                chosen = candidate
                used_lines = len(wrapped_lines)
                break
        else:
            used_lines = 1
        legend.update(chosen)
        return min(legend_cap_h, used_lines + legend_v_gutter) + legend_v_margin

    @staticmethod
    def _normalize_repeat_key(key: str | None) -> str | None:
        if key is None or len(key) != 1 or key.isalnum() or key.isspace():
            return None
        return key


__all__ = ["StatisticsViewPickerModal"]
