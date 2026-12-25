"""Shared harness for Agents-tab display diff tests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from textual.css.query import NoMatches

from sase.ace.tui.actions.agents._display import AgentDisplayMixin
from sase.ace.tui.actions.agents._display_helpers import panel_widget_id_for_key
from sase.ace.tui.actions.agents._display_diff import (
    PanelRebuildScope,
    build_agent_display_diff,
    panel_rebuild_scope,
)
from sase.ace.tui.actions.agents._loading import DISMISSABLE_STATUSES
from sase.ace.tui.actions.agents._refresh_trace import _AgentRefreshTraceRecord
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_group_fold import AgentGroupFoldRegistry
from sase.ace.tui.models.agent_groups import GroupingMode
from sase.ace.tui.models.agent_panel_index import build_agent_panel_index
from sase.ace.tui.models.agent_panels import AgentPanelGroup
from sase.ace.tui.util.debounce import DetailPanelDebouncer
from sase.ace.tui.widgets.agent_list import AgentList


@dataclass
class _Timer:
    stopped: bool = False

    def stop(self) -> None:
        self.stopped = True


class _Size:
    def __init__(self, height: int) -> None:
        self.height = height


class _Container:
    def __init__(self, app: _DisplayDiffApp, children: list[AgentList]) -> None:
        self._app = app
        self.children = list(children)
        self.size = _Size(40)

    def mount(self, widget: AgentList) -> None:
        widget.update_list_calls = getattr(widget, "update_list_calls", 0)
        original_update_list = widget.update_list

        def counted_update_list(*args: Any, **kwargs: Any) -> None:
            widget.update_list_calls += 1  # type: ignore[attr-defined]
            original_update_list(*args, **kwargs)

        widget.update_list = counted_update_list  # type: ignore[method-assign]
        widget.remove = lambda: (  # type: ignore[method-assign]
            self.children.remove(widget) if widget in self.children else None
        )
        self.children.append(widget)
        if widget.id:
            self._app._widgets[f"#{widget.id}"] = widget

    def move_child(
        self,
        child: AgentList,
        *,
        before: AgentList | int | None = None,
        after: AgentList | int | None = None,
    ) -> None:
        if child in self.children:
            self.children.remove(child)
        if before is not None:
            idx = before if isinstance(before, int) else self.children.index(before)
            self.children.insert(idx, child)
        elif after is not None:
            idx = after if isinstance(after, int) else self.children.index(after)
            self.children.insert(idx + 1, child)
        else:
            self.children.append(child)


class _QueryResult:
    def __init__(self, items: list[AgentList]) -> None:
        self._items = items

    def results(self, _type: Any = None) -> Any:
        return iter(self._items)


class _DetailWidget:
    pass


class _FooterWidget:
    pass


class _DisplayDiffApp(AgentDisplayMixin):
    def __init__(
        self,
        agents: list[Agent],
        monkeypatch: Any,
        *,
        merge_tribe_panels: bool = False,
        collapsed_panel_keys: set[str | None] | None = None,
    ) -> None:
        self._agents = list(agents)
        self._fold_counts: dict[str, tuple[int, int]] = {}
        self._agent_search_query = ""
        self._agent_display_last_search_query = ""
        self._agent_detail_debouncer = DetailPanelDebouncer(self)  # type: ignore[arg-type]
        self.current_idx = 0
        self.current_attempt_number = None
        self.refresh_interval = 10
        self.current_tab = "agents"
        self._marked_agents = set()
        self._unread_completed_agent_ids = set()
        self._manual_unread_agent_ids = set()
        self._entry_jump_mode_active = False
        self._entry_jump_index_to_hint = {}
        self._entry_jump_banner_to_hint = {}
        self._countdown_remaining = 0
        self._group_fold_registry = AgentGroupFoldRegistry()
        self._grouping_mode = GroupingMode.STANDARD
        self._current_group_key = None
        self._agent_panels_grouped = merge_tribe_panels
        self._collapsed_panel_keys = set(collapsed_panel_keys or ())
        self._panel_group = AgentPanelGroup.from_agents(
            self._agents,
            merge_tribe_panels=merge_tribe_panels,
            collapsed_panel_keys=self._collapsed_panel_keys,
        )
        self._agents_first_load_done = True
        self._agents_refresh_active_source = "delta"
        self._agents_refresh_trace_records: list[_AgentRefreshTraceRecord] = []
        self._pending_callback: Any = None
        self.info_updates = 0
        self.detail_updates = 0
        self.full_rebuilds = 0

        self._widgets: dict[str, Any] = {
            "#agent-detail-panel": _DetailWidget(),
            "#keybinding-footer": _FooterWidget(),
        }
        panel_widgets: list[AgentList] = []
        self._container = _Container(self, [])
        self._widgets["#agent-list-container"] = self._container

        for key in self._panel_group.panel_keys:
            wid = panel_widget_id_for_key(key)
            widget = AgentList(id=wid)
            widget.update_list_calls = 0  # type: ignore[attr-defined]
            original_update_list = widget.update_list

            def counted_update_list(
                *args: Any,
                _original: Any = original_update_list,
                _widget: AgentList = widget,
                **kwargs: Any,
            ) -> None:
                _widget.update_list_calls += 1  # type: ignore[attr-defined]
                _original(*args, **kwargs)

            monkeypatch.setattr(widget, "update_list", counted_update_list)
            monkeypatch.setattr(widget, "post_message", lambda _msg: None)
            panel_widgets.append(widget)
            self._widgets[f"#{wid}"] = widget
            self._container.children.append(widget)
        self._widgets["#agent-list-container"] = self._container

        self._refresh_panel_widgets(jump_hints=None)

    def query_one(self, selector: str, _type: Any = None) -> Any:
        del _type
        if selector in self._widgets:
            return self._widgets[selector]
        wid = selector.lstrip("#")
        for child in self._container.children:
            if getattr(child, "id", None) == wid:
                self._widgets[selector] = child
                return child
        raise NoMatches(selector)

    def query(self, _selector: str) -> _QueryResult:
        return _QueryResult(self._container.children)

    def set_timer(self, _delay: float, callback: Any) -> _Timer:
        self._pending_callback = callback
        return _Timer()

    def _prune_stale_marked_agents(self) -> None:
        visible = {agent.identity for agent in self._agents}
        self._marked_agents.intersection_update(visible)

    def _update_agents_info_panel(self) -> None:
        self.info_updates += 1

    def _apply_agent_detail_update(self, _detail: Any, _footer: Any) -> None:
        self.detail_updates += 1

    def _refresh_agents_display_impl(
        self, *, list_changed: bool = False, defer_detail: bool = False
    ) -> None:
        del list_changed, defer_detail
        self.full_rebuilds += 1


def by_status_app(agents: list[Agent], monkeypatch: Any) -> _DisplayDiffApp:
    """Build a single-panel app rendered under the BY_STATUS bucket tree."""
    app = _DisplayDiffApp(agents, monkeypatch)
    app._grouping_mode = GroupingMode.BY_STATUS
    # Re-render so the widgets carry the BY_STATUS status-bucket tree (and the
    # per-row patch context the row-patch path reads).
    app._refresh_panel_widgets(jump_hints=None)
    app._agents_refresh_trace_records.clear()
    return app


def _agent(
    name: str,
    *,
    tribe: str | None,
    suffix: str,
    status: str = "RUNNING",
) -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=name,
        project_file="/repo/project/project.sase",
        status=status,
        start_time=datetime(2026, 6, 8, 12, 0, 0),
        agent_name=name,
        raw_suffix=suffix,
        tribe=tribe,
    )


def _workflow_agent(
    name: str,
    *,
    suffix: str,
    status: str = "RUNNING",
    agent_type: AgentType = AgentType.WORKFLOW,
    activity: str | None = None,
    step_output: dict[str, Any] | None = None,
    hidden: bool = False,
    parent_timestamp: str | None = None,
    parent_workflow: str | None = None,
    tribe: str | None = None,
) -> Agent:
    return Agent(
        agent_type=agent_type,
        cl_name=name,
        project_file="/repo/project/project.sase",
        status=status,
        start_time=datetime(2026, 6, 8, 12, 0, 0),
        raw_suffix=suffix,
        workflow=name if agent_type is AgentType.WORKFLOW else None,
        activity=activity,
        step_output=step_output,
        hidden=hidden,
        parent_timestamp=parent_timestamp,
        parent_workflow=parent_workflow,
        tribe=tribe,
    )


def _widget_sel(key: str | None) -> str:
    return f"#{panel_widget_id_for_key(key)}"


def _panel_id(key: str | None) -> str:
    """The widget id a panel's trace records name (no ``#`` selector prefix)."""
    return panel_widget_id_for_key(key)


def _apply_roster(
    app: _DisplayDiffApp, previous: list[Agent], current: list[Agent]
) -> None:
    """Publish *current* over *previous* through the finalize refresh path."""
    app._agents = list(current)
    app._refresh_agents_display_after_finalize(
        previous_agents=list(previous), defer_detail=True
    )


def _panel_attributions(app: _DisplayDiffApp) -> list[tuple[str | None, str | None]]:
    """The ``(panel, reason)`` of every per-panel rebuild the apply recorded."""
    return [
        (record.panel, record.fallback_reason)
        for record in app._agents_refresh_trace_records
        if record.stage == "display_fallback" and record.panel is not None
    ]


def _panel_rows(app: _DisplayDiffApp, key: str | None) -> list[tuple[Any, ...]]:
    """Identities of the rows a panel widget currently holds."""
    return [agent.identity for agent in app._widgets[_widget_sel(key)]._agents]


def _display_costs(app: _DisplayDiffApp) -> list[str | None]:
    return [record.display_cost for record in app._agents_refresh_trace_records]


def _rebuild_scope(
    previous_agents: list[Agent],
    next_agents: list[Agent],
    *,
    by_status: bool = False,
    merge_tribe_panels: bool = False,
) -> PanelRebuildScope:
    """The panels the whole-roster predicates would rebuild for this change."""

    def index(agents: list[Agent]) -> Any:
        return build_agent_panel_index(
            agents,
            dismissable_statuses=DISMISSABLE_STATUSES,
            merge_tribe_panels=merge_tribe_panels,
        )

    return panel_rebuild_scope(
        build_agent_display_diff(previous_agents, next_agents),
        previous_agents,
        next_agents,
        previous_index=index(previous_agents),
        next_index=index(next_agents),
        by_status=by_status,
    )


def _workflow_tree_keys(
    previous_agents: list[Agent],
    next_agents: list[Agent],
    *,
    merge_tribe_panels: bool = False,
) -> set[str | None]:
    """Panel keys whose workflow tree the change touches."""
    scope = _rebuild_scope(
        previous_agents, next_agents, merge_tribe_panels=merge_tribe_panels
    )
    return {key for key, reason in scope.reasons if reason == "workflow_tree_change"}


def _touches_workflow_tree(
    previous_agents: list[Agent],
    next_agents: list[Agent],
) -> bool:
    return bool(_workflow_tree_keys(previous_agents, next_agents))
