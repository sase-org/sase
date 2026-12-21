"""Shared state and style values for the Statistics help modal."""

from __future__ import annotations

from sase.ace.tui.keymaps import StatisticsPaneKeymaps
from sase.stats.ranges import StatsRange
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
GREEN = "#5FD75F"


class StatisticsHelpModalState:
    """Type the modal attributes consumed by its extracted render mixins."""

    _current_view: StatisticsView
    _selected_range: StatsRange
    _projects_group_by: ProjectsGroupBy
    _macros_group_by: MacrosGroupBy
    _perf_group_by: PerfGroupBy
    _footprint_lens: str
    _footprint_actor: str
    _footprint_area: str | None
    _usage_group_by: UsageGroupBy
    _usage_drilldown_provider: str | None
    _project_label: str
    _macro_focus_label: str
    _generated_at: float | None
    _keymaps: StatisticsPaneKeymaps
