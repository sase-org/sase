"""Usage query and view models (no I/O)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sase._project_display_snapshot import ProjectDisplaySnapshot
from sase.stats.ranges import StatsRange
from sase.stats.registry import UsageGroupBy


class UsageStatsUsageError(ValueError):
    """An explicit usage selector (provider or window) is invalid."""


class UsageStatsUnavailableError(RuntimeError):
    """The usage history binding or every requested source is unavailable."""


@dataclass(frozen=True, slots=True)
class UsageStatsQuery:
    """Resolved selectors for one offline usage report."""

    range: StatsRange
    preset: str | None = None
    providers: tuple[str, ...] = ()
    windows: tuple[str, ...] = ()
    group_by: UsageGroupBy = "weekly"
    include_disabled: bool = False
    drilldown_provider: str | None = None


@dataclass(frozen=True, slots=True)
class UsageStatsView:
    """Presentation snapshot; ``data`` is the JSON-safe envelope payload."""

    query: UsageStatsQuery
    providers: tuple[dict[str, Any], ...]
    range_info: dict[str, Any]
    coverage: dict[str, Any]
    summary: dict[str, Any]
    machine: str
    generated_at: str
    timezone: str
    group_by: UsageGroupBy
    drilldown_provider: str | None
    local_activity: dict[str, Any] | None
    disables: dict[str, dict[str, Any]]
    eligible_providers: tuple[str, ...]
    history_only_providers: tuple[str, ...]
    warn_percent: float = 75.0
    critical_percent: float = 90.0
    display_snapshot: ProjectDisplaySnapshot = field(
        default_factory=ProjectDisplaySnapshot
    )
    data: dict[str, Any] = field(default_factory=dict)
