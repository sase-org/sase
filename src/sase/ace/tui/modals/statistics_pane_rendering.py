"""Presentation helpers for the Admin Center Statistics pane."""

from __future__ import annotations

import time
from typing import Any

from rich.align import Align
from rich.console import Group
from rich.panel import Panel
from rich.text import Text
from textual.containers import Horizontal, Vertical
from textual.widgets import Static

from sase.ace.tui.keymaps import StatisticsPaneKeymaps, key_display_name
from sase.core.time import format_local
from sase.project_accents import project_accent
from sase.stats.loader import StatisticsViewData
from sase.stats.ranges import PresetKey, StatsRange
from sase.stats.registry import (
    STATISTICS_VIEW_BY_ID,
    VIEW_LABELS,
    VIEW_ORDER,
    MacrosGroupBy,
    PerfGroupBy,
    ProjectsGroupBy,
    StatisticsView,
    statistics_group_label,
    statistics_view_supports_grouping,
)
from sase.telemetry.render import categorical_color, render_stat_tile
from .statistics_pane_views import StatisticsViewsRenderingMixin

_ACCENT = "#FF87D7"
_CYAN = "#87D7FF"
_GOLD = "#FFD700"
_GREEN = "#5FD75F"


class StatisticsPanePresentationBase(StatisticsViewsRenderingMixin, Vertical):
    """Textual widget base responsible for painting statistics results."""

    _SCOPE_COMPACT_BELOW_WIDTH = 100
    _RUNNERS_STACK_BELOW_WIDTH = 108
    _PERF_STACK_BELOW_WIDTH = 108
    _PAGER_HIDE_BELOW_WIDTH = 80
    _BRAND_HIDE_BELOW_WIDTH = 68

    _keymaps: StatisticsPaneKeymaps
    _view: StatisticsView
    _projects_group_by: ProjectsGroupBy
    _macros_group_by: MacrosGroupBy
    _perf_group_by: PerfGroupBy
    _footprint_lens: str
    _footprint_actor: str
    _footprint_area: str | None
    _project_filter: str | None
    _macro_focus: str | None
    _preset_key: PresetKey | None
    _range: StatsRange
    _loading: bool
    _last_result: StatisticsViewData | None
    _last_error: str
    _stale_at: float | None
    _painted_identity: tuple[object, ...] | None
    _compact_scope: bool
    _runners_stacked: bool
    _perf_stacked: bool
    _picker_open: bool

    def _paint_loading(self) -> None:
        show_tiles = self._view in {"overview", "perf", "footprint"}
        self._set_tiles_visible(show_tiles)
        if show_tiles:
            self._clear_tile_tooltips()
            tile_width = self._tile_width()
            for index in range(5):
                self._update_static(
                    f"#statistics-tile-{index}",
                    self._loading_panel("Loading", width=tile_width, height=6),
                )
        self._update_static(
            "#statistics-body",
            self._loading_panel(
                "Loading statistics",
                width=max(48, int(self.size.width or 100) - 2),
                height=max(8, int(self.size.height or 24) - 12),
            ),
        )

    def _paint_current_view(self) -> None:
        result = self._last_result
        self._update_heading()
        show_tiles = self._view in {"overview", "perf", "footprint"}
        self._set_tiles_visible(show_tiles)
        if result is None or not self._result_paints_view(result, self._view):
            self._paint_loading()
            return
        if self._painted_identity is not None and not self._painted_matches_current():
            try:
                matches_selection = self._result_matches_selection(result)
            except Exception:
                matches_selection = False
            if not matches_selection:
                self._paint_loading()
                return
        if (
            self._view == "runners"
            and result.views is not None
            and not result.views.runners.available
        ):
            self._set_tiles_visible(False)
            self._update_static(
                "#statistics-body",
                self._runners_unavailable_renderable(result),
            )
            return
        if self._view != "footprint" and self._current_view_is_empty(result):
            self._set_tiles_visible(False)
            self._update_static(
                "#statistics-body",
                self._empty_state_renderable(result),
            )
            return
        if self._view == "overview":
            self._paint_overview_tiles(result)
        elif self._view == "perf":
            self._paint_perf_tiles(result)
        elif self._view == "footprint":
            self._paint_footprint_tiles(result)
        self._update_static("#statistics-body", self._view_renderable(result))

    def _paint_footprint_tiles(self, result: StatisticsViewData) -> None:
        if result.footprint is None:
            return
        from sase.footprint.render import tiles_row

        tiles = tiles_row(result.footprint, tile_width=self._tile_width())
        for index, renderable in enumerate(tiles.renderables):
            self._update_static(f"#statistics-tile-{index}", renderable)
        self._clear_tile_tooltips()

    def _result_paints_view(
        self, result: StatisticsViewData, view: StatisticsView
    ) -> bool:
        if view == "footprint":
            return result.footprint is not None
        if view == "projects":
            return result.project_stats is not None
        if view == "perf":
            return result.views is not None and result.perf is not None
        return result.views is not None

    def _current_view_is_empty(self, result: StatisticsViewData) -> bool:
        """Gate the run-count empty state on data the selected view actually uses.

        ``overview`` and ``providers`` are entirely run-derived, so the shared
        run-count check is accurate for them. ``projects`` is empty only when
        the report has no projects: a project with zero local runs can still
        have output or lifetime code. ``activity`` and ``plans_questions`` are
        timestamped by when their skill/memory/plan/question events happened,
        not by when the producing agent launched, so a window with zero
        launches can still hold data for those two. ``runners``, ``macros``,
        and ``perf`` render their own empty states.
        """
        if self._view == "projects":
            return result.project_stats is None or not result.project_stats.projects
        if result.views is None:
            return False
        if self._view == "activity":
            return result.views.activity.empty
        if self._view == "plans_questions":
            return result.views.plans_questions.empty
        if self._view in {"runners", "macros", "perf"}:
            return False
        return result.views.empty

    def _paint_overview_tiles(self, result: StatisticsViewData) -> None:
        if result.views is None:
            return
        overview = result.views.overview
        tile_width = self._tile_width()
        bucket_values = tuple(float(bucket.runs) for bucket in overview.buckets)
        delta = (
            overview.runs_delta_ratio * 100.0
            if overview.runs_delta_ratio is not None
            else None
        )
        tiles = (
            render_stat_tile(
                f"{overview.agents_run}\n✓ {overview.completed}  × {overview.failed}",
                caption="Agents Run",
                width=tile_width,
                height=6,
                key="agents",
                delta=delta,
                sparkline=bucket_values,
            ),
            render_stat_tile(
                overview.success_rate * 100.0,
                caption="Success Rate",
                width=tile_width,
                height=6,
                key="success",
                value_format="percent",
            ),
            render_stat_tile(
                f"{overview.commits}\n{overview.committing_agents} agents · "
                f"{overview.committing_runs} runs",
                caption="Run commits (this machine)",
                width=tile_width,
                height=6,
                key="commits",
            ),
            render_stat_tile(
                f"{overview.plans_proposed}\n{overview.epic_plans} epic · "
                f"{overview.tale_plans} tale",
                caption="Plans Proposed",
                width=tile_width,
                height=6,
                key="plans",
            ),
            render_stat_tile(
                f"{overview.questions}\n{overview.question_sessions} sessions",
                caption="Questions",
                width=tile_width,
                height=6,
                key="questions",
            ),
        )
        for index, renderable in enumerate(tiles):
            self._update_static(f"#statistics-tile-{index}", renderable)
        self._configure_overview_tile_widgets()

    def _paint_perf_tiles(self, result: StatisticsViewData) -> None:
        tile_width = self._tile_width()
        for index, renderable in enumerate(
            self._perf_hero_tiles(result, width=tile_width)
        ):
            self._update_static(f"#statistics-tile-{index}", renderable)
        self._configure_perf_tile_widgets()

    def _paint_error(self, message: str) -> None:
        self._last_error = message
        last = self._last_result
        if last is not None and self._result_paints_view(last, self._view):
            matches = self._painted_identity == self._selection_identity()
            if self._painted_identity is None:
                try:
                    matches = self._result_matches_selection(last)
                except Exception:
                    matches = False
            if matches:
                if self._stale_at is None:
                    self._stale_at = time.time()
                self._update_heading()
                return
        self._stale_at = None
        self._update_heading()
        self._set_tiles_visible(False)
        self._update_static(
            "#statistics-body",
            self._error_state_renderable(message),
        )

    def _result_matches_selection(self, result: StatisticsViewData) -> bool:
        """Return whether ``result`` matches the pane's current selection."""
        raise NotImplementedError

    def _painted_matches_current(self) -> bool:
        """Return whether the painted report belongs to the current user selection."""
        raise NotImplementedError

    def _selection_identity(self) -> tuple[object, ...]:
        """Return the user selection without resolved bounds."""
        raise NotImplementedError

    def _empty_state_message(self) -> str:
        """Describe what's missing for the currently selected view."""
        if self._view == "activity":
            return "No skill or memory activity recorded"
        if self._view == "plans_questions":
            return "No plans or questions recorded"
        if self._view == "projects":
            return "No projects recorded"
        return "No agent runs recorded"

    def _empty_state_renderable(self, result: StatisticsViewData) -> Panel:
        """Build recovery guidance for a range with no matching data."""
        range_key = self._effective_key("cycle_range")
        recovery = Text()
        recovery.append(f"Press {range_key}", style=f"bold {_CYAN}")
        recovery.append(" to widen the range.")
        lines: list[Text] = [
            Text(
                f"{self._empty_state_message()} in "
                f"{result.selected_range.display_label}.",
                style="dim italic",
            ),
            recovery,
        ]
        if result.project_filter is not None:
            project_keys = self._effective_project_keys()
            project_label = result.project_display_snapshot.label_for(
                result.project_filter
            )
            clear_filter = Text()
            clear_filter.append(f"Press {project_keys}", style=f"bold {_GOLD}")
            clear_filter.append(f" to clear the {project_label} project filter.")
            lines.append(clear_filter)
        return Panel(
            Align.center(Group(*lines), vertical="middle"),
            title="Statistics",
            border_style="#444444",
            height=max(8, int(self.size.height or 24) - 11),
        )

    def _error_state_renderable(self, message: str) -> Panel:
        """Build first-load failure guidance using the effective refresh key."""
        refresh_key = self._effective_key("refresh")
        retry = Text()
        retry.append(f"Press {refresh_key}", style=f"bold {_ACCENT}")
        retry.append(" to retry.")
        return Panel(
            Align.center(
                Group(Text(message, style="red"), retry),
                vertical="middle",
            ),
            title="Statistics unavailable",
            border_style="red",
            height=max(8, int(self.size.height or 24) - 11),
        )

    def _runners_unavailable_renderable(self, result: StatisticsViewData) -> Panel:
        """Build guidance for an absent runner payload without hiding other views."""
        refresh_key = self._effective_key("refresh")
        range_key = self._effective_key("cycle_range")
        retry = Text()
        retry.append(f"Press {refresh_key}", style=f"bold {_ACCENT}")
        retry.append(" to retry, or ")
        retry.append(range_key, style=f"bold {_CYAN}")
        retry.append(" to choose another range.")
        lines: list[Text] = [
            Text(
                "No runner occupancy snapshot is available for "
                f"{result.selected_range.display_label}.",
                style="dim italic",
            ),
            Text(
                "The response may be older or partial, or All time may have no "
                "valid runner coverage.",
                style="dim",
            ),
            retry,
        ]
        if result.project_filter is not None:
            project_keys = self._effective_project_keys()
            project_label = result.project_display_snapshot.label_for(
                result.project_filter
            )
            clear_filter = Text()
            clear_filter.append(f"Press {project_keys}", style=f"bold {_GOLD}")
            clear_filter.append(f" to clear the {project_label} project filter.")
            lines.append(clear_filter)
        return Panel(
            Align.center(Group(*lines), vertical="middle"),
            title="Runners unavailable",
            border_style="#444444",
            height=max(8, int(self.size.height or 24) - 11),
        )

    def _heading_text(self) -> Text:
        heading = Text()
        heading.append("Statistics", style=f"bold {_ACCENT}")
        heading.append(" · ")
        heading.append(VIEW_LABELS[self._view], style="bold")
        return heading

    def _brand_text(self) -> Text:
        brand = Text(no_wrap=True, overflow="ellipsis")
        brand.append("Statistics", style=f"bold {_ACCENT}")
        return brand

    def _view_trigger_text(self) -> Text:
        from sase.ace.tui.keymaps import key_display_name
        from sase.ace.tui.keymaps.key_validation import is_unbound_key

        trigger = Text(no_wrap=True, overflow="ellipsis")
        try:
            raw = str(getattr(self._keymaps, "select_view", ""))
            primary = ""
            if not is_unbound_key(raw):
                from sase.ace.tui.keymaps.key_validation import split_key_alternatives

                parts = split_key_alternatives(raw)
                if parts:
                    primary = key_display_name(parts[0])
            if primary:
                trigger.append(f"[ {primary} ] ", style=f"bold reverse {_ACCENT}")
        except Exception:
            pass
        try:
            glyph = STATISTICS_VIEW_BY_ID[self._view].glyph
        except Exception:
            glyph = ""
        if glyph:
            trigger.append(f"{glyph} ", style=f"bold {_ACCENT}")
        trigger.append(VIEW_LABELS[self._view], style="bold")
        trigger.append(" ▾", style=f"bold {_ACCENT}")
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
            from sase.ace.tui.keymaps import key_display_name

            openers = key_display_name(getattr(self._keymaps, "select_view", ""))
            jump = key_display_name(getattr(self._keymaps, "jump_to_entry", ""))
            prev = key_display_name(getattr(self._keymaps, "prev_view", ""))
            nxt = key_display_name(getattr(self._keymaps, "next_view", ""))
            parts = []
            if openers:
                parts.append(f"Open: {openers}")
            if jump:
                parts.append(f"Jump: {jump}")
            if prev or nxt:
                parts.append(f"Cycle: {prev} / {nxt}")
            return " · ".join(parts) if parts else "Open the Statistics view picker"
        except Exception:
            return "Open the Statistics view picker"

    def _pane_width_cells(self) -> int:
        try:
            return int(self.size.width or 0)
        except Exception:
            return 0

    def _status_text(self) -> Text:
        status = Text(no_wrap=True, overflow="ellipsis")
        if self._loading:
            status.append("refreshing…", style="dim italic")
            return status
        if self._stale_at is not None:
            stale = format_local(self._stale_at, "%H:%M:%S")
            status.append(f"stale · {stale}", style=f"italic {_GOLD}")
            if self._last_error:
                status.append(" · ", style="dim")
                status.append("load failed", style="red")
            return status
        if self._last_error:
            status.append("load failed", style="red")
            return status
        if self._last_result is not None:
            width = self._pane_width_cells()
            updated = format_local(self._last_result.generated_at, "%H:%M:%S")
            if width and width < 90:
                status.append("updated", style="dim")
            else:
                status.append(f"updated {updated}", style="dim")
        return status

    @staticmethod
    def _scope_text(key: str, label: str, *, accent: str) -> Text:
        scope = Text(no_wrap=True, overflow="ellipsis")
        scope.append(f" {key} ", style=f"bold reverse {accent}")
        scope.append(f" {label} ", style="bold")
        return scope

    def _range_scope_text(self) -> Text:
        key = "/".join(
            (
                self._effective_key("cycle_range"),
                self._effective_key("cycle_range_reverse"),
            )
        )
        scope = self._scope_text(key, "Range", accent=_CYAN)
        if self._preset_key is None:
            scope.append("Custom", style=f"bold {_CYAN}")
            scope.append(" · ", style="dim")
        scope.append(self._range.display_label, style=f"bold {_CYAN}")
        if not self._compact_scope:
            scope.append(" · ", style="dim")
            scope.append(self._range.label, style=_CYAN)
        return scope

    def _group_scope_text(self) -> Text:
        key = self._effective_key("cycle_group")
        scope = self._scope_text(key, "Group", accent=_GREEN)
        if self._view == "projects":
            scope.append(
                "Projects · "
                f"{statistics_group_label('projects', self._effective_projects_group_by())}",
                style=f"bold {_GREEN}",
            )
        elif self._view == "macros":
            scope.append(
                f"Macros · {statistics_group_label('macros', self._macros_group_by)}",
                style=f"bold {_GREEN}",
            )
        elif self._view == "perf":
            scope.append(
                f"Perf · {statistics_group_label('perf', self._perf_group_by)}",
                style=f"bold {_GREEN}",
            )
        elif self._view == "footprint":
            scope.append(
                "Footprint · "
                f"{statistics_group_label('footprint', self._footprint_lens)}",
                style=f"bold {_GREEN}",
            )
        else:
            scope.append("—", style="dim")
        return scope

    def _actor_scope_text(self) -> Text:
        scope = self._scope_text(
            self._effective_key("cycle_actor"), "Actor", accent=_GOLD
        )
        scope.append(self._footprint_actor.title(), style=f"bold {_GOLD}")
        return scope

    def _project_scope_text(self) -> Text:
        key = self._effective_project_keys()
        scope = self._scope_text(key, "Project", accent=_GOLD)
        if self._project_filter is None:
            project_label = "All projects"
            label_style = "dim" if self._view == "perf" else f"bold {_GOLD}"
            scope.append(project_label, style=label_style)
        else:
            project_label = self._project_filter
            if self._last_result is not None:
                project_label = self._last_result.project_display_snapshot.label_for(
                    self._project_filter
                )
            if self._view == "perf":
                scope.append(project_label, style="dim")
            else:
                scope.append(
                    "■ ",
                    style=project_accent(
                        self._project_filter,
                        among=(self._project_filter,),
                    ),
                )
                scope.append(project_label, style=f"bold {_GOLD}")
        if self._view == "perf":
            scope.append(" · not applied", style="dim")
        return scope

    def _macro_scope_text(self) -> Text:
        scope = self._scope_text(
            self._effective_macro_keys(),
            "Macro",
            accent=_ACCENT,
        )
        if self._macro_focus is None:
            scope.append("All macros", style=f"bold {_ACCENT}")
        else:
            scope.append("■ ", style=categorical_color(self._macro_focus))
            scope.append(f"#{self._macro_focus}", style=f"bold {_ACCENT}")
        return scope

    def _hints_text(self) -> Text:
        hints = Text(justify="center")
        view_keys = self._effective_key("select_view")
        cycle_keys = (
            f"{self._effective_key('prev_view')} / {self._effective_key('next_view')}"
        )
        if self._view == "footprint":
            hints.append(
                f"{view_keys} view   {cycle_keys} cycle   "
                f"{self._effective_key('cycle_range')} range   "
                f"{self._effective_key('cycle_group')} lens   "
                f"{self._effective_key('cycle_actor')} actor   "
                f"{self._effective_key('prev_row')}/{self._effective_key('next_row')} rows",
                style=f"bold {_ACCENT}",
            )
            if self._footprint_area is None and self._footprint_lens == "map":
                hints.append(f"   {self._effective_key('open_row')} area")
            elif self._footprint_area is not None:
                hints.append(f"   {self._effective_key('drill_up')} map")
            hints.append(f"   {self._effective_key('find_feature')} find")
            hints.append(f"   {self._effective_key('copy_feature_id')} copy id")
            hints.append(f"   {self._effective_key('refresh')} refresh")
            hints.append(f"   {self._effective_key('help')} help")
            return hints
        hints.append(
            f"{view_keys} view   {cycle_keys} cycle",
            style=f"bold {_ACCENT}",
        )
        for action, description, color in (
            ("custom_range", "custom range", _CYAN),
            ("scroll_down", "scroll", _ACCENT),
            ("refresh", "refresh", _ACCENT),
            ("help", "help", _ACCENT),
        ):
            hints.append("   ")
            key = self._effective_key(action)
            if action == "scroll_down":
                key = self._effective_scroll_keys()
            hints.append(key, style=f"bold {color}")
            hints.append(f" {description}")
        if self._view == "macros":
            hints.append("   ")
            hints.append(
                self._effective_key("focus_macro"),
                style=f"bold {_ACCENT}",
            )
            hints.append(" focus")
        return hints

    def _effective_scroll_keys(self) -> str:
        """Combine the effective half-page keys without wasting footer width."""
        down = self._effective_key("scroll_down")
        up = self._effective_key("scroll_up")
        prefix = "Ctrl+"
        if down.startswith(prefix) and up.startswith(prefix):
            return f"{down}/{up.removeprefix(prefix)}"
        return f"{down}/{up}"

    def _effective_project_keys(self) -> str:
        """Combine the configured forward and reverse project-filter keys."""
        return "/".join(
            (
                self._effective_key("cycle_project_filter"),
                self._effective_key("cycle_project_filter_reverse"),
            )
        )

    def _effective_macro_keys(self) -> str:
        """Combine the configured focus and clear-focus keys."""
        return "/".join(
            (
                self._effective_key("focus_macro"),
                self._effective_key("clear_macro_focus"),
            )
        )

    def _effective_key(self, action: str) -> str:
        """Return the configured display key for one Statistics action."""
        return key_display_name(getattr(self._keymaps, action))

    def _update_heading(self) -> None:
        self._update_static("#statistics-brand", self._brand_text())
        self._update_static("#statistics-view-trigger", self._view_trigger_text())
        self._update_static("#statistics-view-count", self._view_position_text())
        self._update_static("#statistics-status", self._status_text())
        try:
            tooltip = self._view_tooltip_text()
            for selector in (
                "#statistics-view-trigger",
                "#statistics-view-count",
                "#statistics-view-prev",
                "#statistics-view-next",
            ):
                try:
                    self.query_one(selector, Static).tooltip = tooltip
                except Exception:
                    pass
        except Exception:
            pass
        try:
            width = self._pane_width_cells()
            show_pager = not width or width >= self._PAGER_HIDE_BELOW_WIDTH
            show_brand = not width or width >= self._BRAND_HIDE_BELOW_WIDTH
            try:
                from textual.containers import Horizontal as _H

                pager = self.query_one("#statistics-view-pager", _H)
                pager.display = show_pager
            except Exception:
                for arrow in ("#statistics-view-prev", "#statistics-view-next"):
                    try:
                        self.query_one(arrow, Static).display = show_pager
                    except Exception:
                        pass
            try:
                self.query_one("#statistics-brand", Static).display = show_brand
            except Exception:
                pass
        except Exception:
            pass
        self._update_scope()

    def _update_scope(self) -> None:
        self._update_static("#statistics-scope-range", self._range_scope_text())
        try:
            group_scope = self.query_one("#statistics-scope-group", Static)
            group_scope.set_class(
                not statistics_view_supports_grouping(self._view),
                "hidden",
            )
            group_scope.update(self._group_scope_text())
        except Exception:
            pass
        try:
            actor_scope = self.query_one("#statistics-scope-actor", Static)
            actor_scope.set_class(self._view != "footprint", "hidden")
            actor_scope.update(self._actor_scope_text())
        except Exception:
            pass
        try:
            project_scope = self.query_one("#statistics-scope-project", Static)
            project_scope.set_class(self._view == "footprint", "hidden")
        except Exception:
            pass
        self._update_static("#statistics-scope-project", self._project_scope_text())
        try:
            macro_scope = self.query_one("#statistics-scope-macro", Static)
            macro_scope.set_class(self._view != "macros", "hidden")
            macro_scope.update(self._macro_scope_text())
        except Exception:
            pass

    def _update_hints(self) -> None:
        self._update_static("#statistics-hints", self._hints_text())

    def _set_tiles_visible(self, visible: bool) -> None:
        try:
            self.query_one("#statistics-tiles", Horizontal).display = visible
        except Exception:
            pass

    def _update_static(self, selector: str, content: Any) -> None:
        try:
            self.query_one(selector, Static).update(content)
        except Exception:
            pass

    def _configure_overview_tile_widgets(self) -> None:
        """Restore Overview click-through tooltips after a Perf paint."""
        return

    def _configure_perf_tile_widgets(self) -> None:
        """Drop Overview tooltips so Perf tiles are not click-affordances."""
        self._clear_tile_tooltips()

    def _clear_tile_tooltips(self) -> None:
        for index in range(5):
            try:
                self.query_one(f"#statistics-tile-{index}", Static).tooltip = None
            except Exception:
                pass

    def _is_active_tab(self) -> bool:
        try:
            return getattr(self.screen, "_active_tab", None) == self.id
        except Exception:
            return False

    def _tile_width(self) -> int:
        width = max(60, int(self.size.width or 100))
        return max(12, (width - 4) // 5)

    @staticmethod
    def _loading_panel(
        label: str,
        *,
        width: int = 18,
        height: int = 6,
    ) -> Panel:
        return Panel(
            Align.center(Text(label, style="dim italic"), vertical="middle"),
            border_style="#444444",
            width=width,
            height=height,
            padding=0,
        )


__all__ = ["StatisticsPanePresentationBase"]
