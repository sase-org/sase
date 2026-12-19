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
from sase.ace.tui.provider_styles import provider_emoji_badge, provider_name_style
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
    UsageGroupBy,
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
    _usage_group_by: UsageGroupBy
    _usage_drilldown_provider: str | None
    _footprint_lens: str
    _footprint_actor: str
    _footprint_area: str | None
    _project_filter: str | None
    _macro_focus: str | None
    _preset_key: PresetKey | None
    _range: StatsRange
    _loading: bool
    _pending_load: bool
    _last_result: StatisticsViewData | None
    _last_error: str
    _stale_at: float | None
    _painted_identity: tuple[object, ...] | None
    _compact_scope: bool
    _runners_stacked: bool
    _perf_stacked: bool
    _active_picker: Any | None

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
        if view == "usage":
            return result.usage_stats is not None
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
        ``perf``, and ``usage`` render their own empty states.
        """
        if self._view == "usage":
            return False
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
                (
                    f"{overview.plans_proposed}\n{overview.legend_plans} legend · "
                    f"{overview.epic_plans} epic · {overview.tale_plans} tale"
                    if overview.legend_plans
                    else f"{overview.plans_proposed}\n{overview.epic_plans} epic · "
                    f"{overview.tale_plans} tale"
                ),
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

    def _brand_text(self) -> Text:
        brand = Text(no_wrap=True, overflow="ellipsis")
        brand.append("Statistics", style=f"bold {_ACCENT}")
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
                trigger.append(f" {primary} ", style=f"bold reverse {_ACCENT}")
                trigger.append(" ")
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
                    status.append(f"stale · {stale}", style=f"italic {_GOLD}")
                    status.append(" · ", style="dim")
                    status.append("load failed", style="red")
                elif available >= compact_len:
                    status.append("stale", style=f"italic {_GOLD}")
                    status.append(" · ", style="dim")
                    status.append("load failed", style="red")
                else:
                    status.append("load failed", style="red")
                return status
            full_stale = f"stale · {stale}"
            if not pane_width or available >= len(full_stale):
                status.append(full_stale, style=f"italic {_GOLD}")
            else:
                status.append("stale", style=f"italic {_GOLD}")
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

    @staticmethod
    def _scope_text(key: str, label: str, *, accent: str) -> Text:
        scope = Text(no_wrap=True, overflow="ellipsis")
        scope.append(f" {key} ", style=f"bold reverse {accent}")
        scope.append(f" {label} ", style="bold")
        return scope

    def _range_scope_text(self) -> Text:
        key = self._join_bound_keys("cycle_range", "cycle_range_reverse", sep="/")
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
        elif self._view == "usage":
            if self._usage_drilldown_provider is not None:
                drill_key = self._effective_key("drill_up")
                drill_scope = self._scope_text(drill_key, "Provider", accent=_GREEN)
                badge = provider_emoji_badge(self._usage_drilldown_provider)
                if badge:
                    drill_scope.append(f"{badge} ")
                drill_scope.append(
                    self._usage_drilldown_provider,
                    style=provider_name_style(self._usage_drilldown_provider),
                )
                return drill_scope
            scope.append(
                f"Usage · {statistics_group_label('usage', self._usage_group_by)}",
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
        not_applied = self._view in {"perf", "usage"}
        if self._project_filter is None:
            project_label = "All projects"
            label_style = "dim" if not_applied else f"bold {_GOLD}"
            scope.append(project_label, style=label_style)
        else:
            project_label = self._project_filter
            if self._last_result is not None:
                project_label = self._last_result.project_display_snapshot.label_for(
                    self._project_filter
                )
            if not_applied:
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
        if not_applied:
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

    def _join_bound_keys(self, *actions: str, sep: str = " / ") -> str:
        keys = [key for action in actions if (key := self._effective_key(action))]
        return sep.join(keys)

    def _hints_text(self) -> Text:
        hints = Text(justify="center")
        view_keys = self._effective_key("select_view")
        cycle_keys = self._join_bound_keys("prev_view", "next_view")
        accent_bold = f"bold {_ACCENT}"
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
            ("custom_range", "custom range", _CYAN),
            ("scroll_down", "scroll", _ACCENT),
            ("refresh", "refresh", _ACCENT),
            ("help", "help", _ACCENT),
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

    def _effective_project_keys(self) -> str:
        """Combine the configured forward and reverse project-filter keys."""
        return self._join_bound_keys(
            "cycle_project_filter",
            "cycle_project_filter_reverse",
            sep="/",
        )

    def _effective_macro_keys(self) -> str:
        """Combine the configured focus and clear-focus keys."""
        return self._join_bound_keys("focus_macro", "clear_macro_focus", sep="/")

    def _effective_key(self, action: str) -> str:
        """Return the configured display key for one Statistics action."""
        return key_display_name(getattr(self._keymaps, action))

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
