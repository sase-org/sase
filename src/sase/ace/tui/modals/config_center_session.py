"""Per-process Admin Center entry-selection bookmarks."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from .config_hub_session import ConfigHubSessionState

if TYPE_CHECKING:
    from sase.project_onboarding.configured import ConfiguredProject
    from sase.updates.incoming_commits import IncomingCommits, IncomingCommitsCacheKey

    from .plugins_browser_loading import PluginsLoadResult

ProjectsSubTab = Literal["projects", "repos", "workspaces"]


def _default_procs_query() -> str:
    """Return the configured default query for the Admin Center Procs pane."""
    from sase.config import load_merged_config

    merged = load_merged_config()
    ace_cfg = merged.get("ace", {}) if isinstance(merged, dict) else {}
    procs_cfg = ace_cfg.get("procs", {}) if isinstance(ace_cfg, dict) else {}
    value = procs_cfg.get("default_query", "") if isinstance(procs_cfg, dict) else ""
    return value if isinstance(value, str) else ""


@dataclass
class SelectionBookmark:
    """Requested selection plus the row a staged rebuild currently displays.

    ``identity``/``row`` hold the entry a caller has requested. When an
    asynchronous data source has not finished loading, a rebuild instead
    paints a stand-in row into ``displayed_identity``/``displayed_row`` and
    sets ``provisional`` so later callers know the paint does not satisfy the
    request.
    """

    identity: str | None = None
    row: int | None = None
    displayed_identity: str | None = None
    displayed_row: int | None = None
    provisional: bool = False

    def record(self, identity: str | None, row: int | None) -> None:
        """Store a user selection or an authoritative rebuild result."""
        self.identity = identity
        self.row = row
        self.displayed_identity = identity
        self.displayed_row = row
        self.provisional = False

    def display(self, identity: str | None, row: int | None) -> None:
        """Track a provisional row without replacing the requested selection."""
        self.displayed_identity = identity
        self.displayed_row = row
        self.provisional = True

    def rekey(self, old_identity: str, new_identity: str) -> None:
        """Replace a requested/displayed identity after its stable key is minted."""
        if self.identity == old_identity:
            self.identity = new_identity
        if self.displayed_identity == old_identity:
            self.displayed_identity = new_identity


@dataclass
class ProjectsSessionState:
    """Session-only cursor state for the Projects pane and sub-tabs."""

    active_subtab: ProjectsSubTab = "projects"
    projects: SelectionBookmark = field(default_factory=SelectionBookmark)
    repos: SelectionBookmark = field(default_factory=SelectionBookmark)
    workspaces: SelectionBookmark = field(default_factory=SelectionBookmark)
    repos_project_filter: str | None = None
    workspaces_project_filter: str | None = None
    project_filter_seeded: bool = False
    current_project_key: str | None = None
    current_project_name: str | None = None
    current_project_accent: str = ""
    configured_projects: tuple[ConfiguredProject, ...] = ()


@dataclass
class ProcsSessionState:
    """Session-only cursor state for the Tasks pane."""

    all_sessions: bool = False
    task: SelectionBookmark = field(default_factory=SelectionBookmark)
    query: str = field(default_factory=_default_procs_query)
    # True once a query was committed (even ``""``); never reseed after that.
    query_initialized: bool = False


@dataclass
class ToolRunsSessionState:
    """Session-only cursor state for the Admin Center Tools pane."""

    active_view: str = "runs"
    run: SelectionBookmark = field(default_factory=SelectionBookmark)
    failure: SelectionBookmark = field(default_factory=SelectionBookmark)
    catalog: SelectionBookmark = field(default_factory=SelectionBookmark)
    all_projects: bool = False
    query: str = ""
    pending_run_id: str | None = None


@dataclass
class UpdatesSessionState:
    """Session-only cursor state for the Updates pane."""

    rows: SelectionBookmark = field(default_factory=SelectionBookmark)
    agent_cli_history_all: bool = False
    #: Last successfully applied online-mode inventory (rows included), shared
    #: across Admin Center reopens so the tab paints instantly with no worker.
    inventory: PluginsLoadResult | None = None
    #: Session-shared incoming-commit LRU, bounded by the pane's existing cap.
    incoming_commit_cache: OrderedDict[IncomingCommitsCacheKey, IncomingCommits] = (
        field(default_factory=OrderedDict)
    )

    def invalidate_inventory(self) -> None:
        """Drop the remembered inventory after a local mutation."""
        self.inventory = None


@dataclass
class StatisticsSessionState:
    """Session-only navigation state for the Statistics pane."""

    active_view: str = "overview"
    previous_view: str | None = None
    recent_views: tuple[str, ...] = ()

    def normalize(self) -> StatisticsSessionState:
        """Normalize stored view ids in place, dropping invalid or redundant entries."""
        from sase.stats.registry import VIEW_ORDER, validated_statistics_view

        active = validated_statistics_view(self.active_view)
        if active is None:
            active = "overview"
        previous = (
            validated_statistics_view(self.previous_view)
            if self.previous_view
            else None
        )
        if previous == active:
            previous = None
        seen: list[str] = []
        for raw in self.recent_views:
            normalized = validated_statistics_view(raw)
            if normalized is None or normalized in seen:
                continue
            seen.append(normalized)
        bound = max(1, len(VIEW_ORDER))
        self.active_view = active
        self.previous_view = previous
        self.recent_views = tuple(seen[:bound])
        return self

    def normalized(self) -> StatisticsSessionState:
        """Return a normalized copy with registry-backed view ids."""
        return StatisticsSessionState(
            active_view=self.active_view,
            previous_view=self.previous_view,
            recent_views=self.recent_views,
        ).normalize()

    def record_transition(self, old_view: str, new_view: str) -> None:
        """Record one real view change, keeping recency duplicate-free."""
        from sase.stats.registry import VIEW_ORDER, validated_statistics_view

        old = validated_statistics_view(old_view)
        new = validated_statistics_view(new_view)
        if old is None or new is None or old == new:
            return
        self.previous_view = old
        self.active_view = new
        recency = [new, old]
        for raw in self.recent_views:
            normalized = validated_statistics_view(raw)
            if normalized is None or normalized in recency:
                continue
            recency.append(normalized)
        bound = max(1, len(VIEW_ORDER))
        self.recent_views = tuple(recency[:bound])


@dataclass
class AdminCenterSessionState:
    """Bounded Admin Center entry bookmarks for one ACE process."""

    config: SelectionBookmark = field(default_factory=SelectionBookmark)
    logs: SelectionBookmark = field(default_factory=SelectionBookmark)
    machines: SelectionBookmark = field(default_factory=SelectionBookmark)
    procs: ProcsSessionState = field(default_factory=ProcsSessionState)
    projects: ProjectsSessionState = field(default_factory=ProjectsSessionState)
    tools: ToolRunsSessionState = field(default_factory=ToolRunsSessionState)
    updates: UpdatesSessionState = field(default_factory=UpdatesSessionState)
    macros: SelectionBookmark = field(default_factory=SelectionBookmark)
    config_hub: ConfigHubSessionState = field(default_factory=ConfigHubSessionState)
    statistics: StatisticsSessionState = field(default_factory=StatisticsSessionState)


__all__ = [
    "AdminCenterSessionState",
    "ConfigHubSessionState",
    "ProcsSessionState",
    "ProjectsSessionState",
    "ProjectsSubTab",
    "SelectionBookmark",
    "StatisticsSessionState",
    "ToolRunsSessionState",
    "UpdatesSessionState",
]
