"""View and control descriptions for the Statistics help modal."""

from __future__ import annotations

from rich.text import Text

from sase.ace.tui.keymaps import key_display_name, statistics_help_bindings
from sase.ace.tui.keymaps.metadata import _STATISTICS_BINDING_META
from sase.stats.registry import (
    STATISTICS_VIEW_BY_ID,
    VIEW_DESCRIPTIONS,
    VIEW_LABELS,
    VIEW_ORDER,
    statistics_group_label,
    statistics_view_supports_grouping,
)
from sase.ace.tui.modals.statistics_view_picker_model import (
    STATISTICS_VIEW_DIGIT_MAP,
    resolve_picker_repeat_key,
)
from ._statistics_help_modal_shared import ACCENT, CYAN, StatisticsHelpModalState


class StatisticsHelpContentMixin(StatisticsHelpModalState):
    """Render the view list and context-sensitive keybinding descriptions."""

    def _views_text(self) -> Text:
        text = Text()
        for index, view in enumerate(VIEW_ORDER):
            if index:
                text.append("\n")
            marker = "●" if view == self._current_view else "○"
            marker_style = f"bold {ACCENT}" if view == self._current_view else "dim"
            digit = STATISTICS_VIEW_DIGIT_MAP.get(view)
            glyph = STATISTICS_VIEW_BY_ID[view].glyph
            shortcut_prefix = f"{digit} " if digit else "  "
            text.append(f"{marker} {shortcut_prefix}{glyph} ", style=marker_style)
            text.append(VIEW_LABELS[view], style="bold")
            if view == self._current_view:
                text.append(" (current)", style=marker_style)
            text.append(f" — {VIEW_DESCRIPTIONS[view]}", style="dim")
        return text

    def _controls_text(self) -> Text:
        bindings = statistics_help_bindings(self._keymaps)
        text = Text()
        visible_count = 0
        for (action, description), (key, _) in zip(
            _STATISTICS_BINDING_META, bindings, strict=True
        ):
            if not key:
                continue
            if action in {
                "cycle_actor",
                "find_feature",
                "copy_feature_id",
                "keep_feature",
                "later_feature",
                "cut_feature",
                "undo_feature_decision",
                "finish_footprint_review",
            } and (self._current_view != "footprint"):
                continue
            if action in {"next_row", "prev_row"} and self._current_view not in {
                "footprint",
                "usage",
            }:
                continue
            if action == "open_row" and not (
                (
                    self._current_view == "footprint"
                    and self._footprint_lens == "map"
                    and self._footprint_area is None
                )
                or (
                    self._current_view == "usage"
                    and self._usage_drilldown_provider is None
                )
            ):
                continue
            if action == "drill_up" and not (
                (self._current_view == "footprint" and self._footprint_area is not None)
                or (
                    self._current_view == "usage"
                    and self._usage_drilldown_provider is not None
                )
            ):
                continue
            if action == "cycle_group" and (
                not statistics_view_supports_grouping(self._current_view)
                or (
                    self._current_view == "usage"
                    and self._usage_drilldown_provider is not None
                )
            ):
                continue
            if (
                action in {"cycle_project_filter", "cycle_project_filter_reverse"}
                and self._current_view == "footprint"
            ):
                continue
            if (
                action in {"focus_macro", "clear_macro_focus"}
                and self._current_view != "macros"
            ):
                continue
            if visible_count:
                text.append("\n")
            display_key = key
            display_desc = description
            if self._current_view == "usage":
                if action == "next_row":
                    display_desc = "Next Row"
                elif action == "prev_row":
                    display_desc = "Previous Row"
                    if "k" not in key.split(" / "):
                        display_key = f"{key} / k"
                elif action == "open_row":
                    display_desc = "Open Provider"
                elif action == "drill_up":
                    display_desc = "Back to Overview"
            text.append(f" {display_key} ", style=f"bold reverse {ACCENT}")
            text.append(f" {display_desc}", style="bold")
            text.append(f" — {self._control_value(action)}", style="dim")
            visible_count += 1
        return text

    def _control_value(self, action: str) -> str:
        if action in {"prev_view", "next_view"}:
            return f"current view: {VIEW_LABELS[self._current_view]}"
        if action == "select_view":
            key = key_display_name(self._keymaps.select_view)
            digits = tuple(
                digit
                for view in VIEW_ORDER
                if (digit := STATISTICS_VIEW_DIGIT_MAP.get(view))
            )
            if len(digits) > 1:
                digit_phrase = f"digits {digits[0]}-{digits[-1]} jump when empty; "
            elif digits:
                digit_phrase = f"digit {digits[0]} jumps when empty; "
            else:
                digit_phrase = ""
            return (
                f"press {key} to open picker; type to filter by name or metric "
                f"(e.g. usage for the 10th view); "
                f"{digit_phrase}"
                f"Enter selects, Esc cancels; current view: {VIEW_LABELS[self._current_view]}"
            )
        if action == "jump_to_entry":
            key = key_display_name(self._keymaps.jump_to_entry)
            opener = key_display_name(self._keymaps.select_view)
            open_phrase = (
                f"press {key} to open picker like {opener}"
                if opener
                else f"press {key} to open picker"
            )
            repeat_key = resolve_picker_repeat_key(self._keymaps.jump_to_entry)
            if repeat_key is not None:
                return (
                    f"{open_phrase}; "
                    f"empty {repeat_key} returns to Last when available; Esc cancels"
                )
            return (
                f"{open_phrase}; "
                "type to filter or press Enter for Last when available; Esc cancels"
            )
        if action in {"cycle_range", "cycle_range_reverse"}:
            return (
                f"{self._selected_range.display_label} · {self._selected_range.label}"
            )
        if action == "custom_range":
            return "enter a preset like yesterday, a duration, or calendar dates"
        if action == "cycle_group":
            if self._current_view == "macros":
                return f"Macros · {self._macros_group_label()}"
            if self._current_view == "perf":
                return f"Perf · {self._perf_group_label()}"
            if self._current_view == "footprint":
                return (
                    "Footprint · "
                    f"{statistics_group_label('footprint', self._footprint_lens)}"
                )
            if self._current_view == "usage":
                return f"Usage · {self._usage_group_label()}"
            return f"Projects · {self._projects_group_label()}"
        if action == "cycle_actor":
            return f"current actor: {self._footprint_actor}"
        if action == "next_row":
            if self._current_view == "usage":
                return "move down in the Usage provider or window list"
            return "move down in the Footprint list"
        if action == "prev_row":
            if self._current_view == "usage":
                return "move up in the Usage provider or window list (k also moves up)"
            return "move up in the Footprint list"
        if action == "open_row":
            if self._current_view == "usage":
                return "drill into the selected provider"
            return "open the selected map area"
        if action == "drill_up":
            if self._current_view == "usage":
                return "return from provider drilldown to Usage overview"
            return "return from the selected area to the map"
        if action == "find_feature":
            return "find any catalog feature and drill to its area"
        if action == "copy_feature_id":
            return "copy the selected feature ID (or area name)"
        if action == "keep_feature":
            return "choose a reason and keep the selected feature"
        if action == "later_feature":
            return "snooze the selected feature for 30 days"
        if action == "cut_feature":
            return "mark the selected feature for an agent review plan"
        if action == "undo_feature_decision":
            return "clear the selected feature's local review decision"
        if action == "finish_footprint_review":
            return "confirm and launch #footprint_review for marked decisions"
        if action == "cycle_project_filter":
            return f"next ranked project (seeded); current: {self._project_label}"
        if action == "cycle_project_filter_reverse":
            return f"previous ranked project (seeded); current: {self._project_label}"
        if action == "focus_macro":
            return f"choose from loaded macros; current: {self._macro_focus_label}"
        if action == "clear_macro_focus":
            return f"return to All macros; current: {self._macro_focus_label}"
        if action in {"scroll_down", "scroll_up"}:
            return "move the Statistics body by half of its visible height"
        if action == "refresh":
            return "reload now; auto-refreshes every 30 seconds while visible"
        if action == "help":
            return "this contextual guide"
        return ""

    def _projects_group_label(self) -> str:
        return statistics_group_label("projects", self._projects_group_by)

    def _macros_group_label(self) -> str:
        return statistics_group_label("macros", self._macros_group_by)

    def _perf_group_label(self) -> str:
        return statistics_group_label("perf", self._perf_group_by)

    def _usage_group_label(self) -> str:
        return statistics_group_label("usage", self._usage_group_by)
