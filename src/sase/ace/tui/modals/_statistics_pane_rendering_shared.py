"""Shared state and helpers for the Statistics pane rendering mixins."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from textual.widgets import Static

from sase.ace.tui.keymaps import StatisticsPaneKeymaps, key_display_name
from sase.stats.loader import StatisticsViewData
from sase.stats.ranges import PresetKey, StatsRange
from sase.stats.registry import (
    MacrosGroupBy,
    PerfGroupBy,
    ProjectsGroupBy,
    StatisticsView,
    UsageGroupBy,
)

ACCENT = "#FF87D7"
CYAN = "#87D7FF"
GOLD = "#FFD700"


class StatisticsRenderingSharedMixin:
    """Pane state, keymap labels, and paint primitives shared by every surface."""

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
    size: Any

    if TYPE_CHECKING:

        def query_one(self, *args: Any, **kwargs: Any) -> Any: ...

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

    def _painted_matches_current(self) -> bool:
        """Return whether the painted report belongs to the current user selection."""
        raise NotImplementedError

    def _join_bound_keys(self, *actions: str, sep: str = " / ") -> str:
        keys = [key for action in actions if (key := self._effective_key(action))]
        return sep.join(keys)

    def _effective_project_keys(self) -> str:
        """Combine the configured forward and reverse project-filter keys."""
        return self._join_bound_keys(
            "cycle_project_filter",
            "cycle_project_filter_reverse",
            sep="/",
        )

    def _effective_key(self, action: str) -> str:
        """Return the configured display key for one Statistics action."""
        return key_display_name(getattr(self._keymaps, action))

    def _update_static(self, selector: str, content: Any) -> None:
        try:
            self.query_one(selector, Static).update(content)
        except Exception:
            pass


__all__ = ["ACCENT", "CYAN", "GOLD", "StatisticsRenderingSharedMixin"]
