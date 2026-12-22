"""Presentation helpers for the Admin Center Statistics pane."""

from __future__ import annotations

import time

from textual.containers import Horizontal, Vertical
from textual.widgets import Static

from sase.stats.loader import StatisticsViewData
from sase.telemetry.render import render_stat_tile
from ._statistics_pane_rendering_heading import StatisticsHeadingRenderingMixin
from ._statistics_pane_rendering_hints import StatisticsHintsRenderingMixin
from ._statistics_pane_rendering_scope import StatisticsScopeRenderingMixin
from ._statistics_pane_rendering_states import StatisticsStatePanelsMixin
from .statistics_pane_views import StatisticsViewsRenderingMixin


# The pane-surface mixins must precede ``StatisticsViewsRenderingMixin``: its view
# mixins declare raising stubs for key helpers that the surface mixins implement.
class StatisticsPanePresentationBase(
    StatisticsHeadingRenderingMixin,
    StatisticsScopeRenderingMixin,
    StatisticsHintsRenderingMixin,
    StatisticsStatePanelsMixin,
    StatisticsViewsRenderingMixin,
    Vertical,
):
    """Textual widget base responsible for painting statistics results."""

    _SCOPE_COMPACT_BELOW_WIDTH = 100
    _RUNNERS_STACK_BELOW_WIDTH = 108
    _PERF_STACK_BELOW_WIDTH = 108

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

    def _selection_identity(self) -> tuple[object, ...]:
        """Return the user selection without resolved bounds."""
        raise NotImplementedError

    def _set_tiles_visible(self, visible: bool) -> None:
        try:
            self.query_one("#statistics-tiles", Horizontal).display = visible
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


__all__ = ["StatisticsPanePresentationBase"]
