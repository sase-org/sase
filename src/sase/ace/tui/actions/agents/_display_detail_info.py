"""Agents-tab info-panel metrics and display helpers."""

from __future__ import annotations

import logging
from inspect import signature
from typing import TYPE_CHECKING, Any, NamedTuple

from ...models._agent_clan import sase_agent_status_counts
from ...models.agent_groups import GroupingMode
from ...models.agent_runner_slots import RunnerCapacitySnapshot
from ...util.trace import tui_trace

if TYPE_CHECKING:
    from ...models import Agent
    from ...models.agent import AgentType

log = logging.getLogger(__name__)
_NEUTRAL_RUNNER_CAPACITY = RunnerCapacitySnapshot()


class _AgentInfoMetrics(NamedTuple):
    """Header status counts, with ``monitoring`` last to keep older indexes."""

    unread: int
    asking: int
    running: int
    waiting: int
    failed: int
    read: int
    sase_agent_count: int
    starting: int
    named_procs: int
    monitoring: int = 0


class AgentInfoDisplayMixin:
    """Compute and render Agents-tab position and status information."""

    current_idx: int
    refresh_interval: int
    _agents: list[Agent]
    _unread_completed_agent_ids: set[tuple[AgentType, str, str | None]]
    _agent_search_query: str
    _agent_search_query_seeded: bool
    _grouping_mode: GroupingMode
    _current_group_key: tuple[str, ...] | None
    _countdown_remaining: int
    _agent_info_metrics_cache: tuple[Any, ...] | None
    _agent_runner_capacity: RunnerCapacitySnapshot

    def _update_agents_info_panel(self) -> None:
        """Update the agents info panel with current position and countdown."""
        with tui_trace("agents.update_info_panel", agents=len(self._agents)):
            self._update_agents_info_panel_impl()

    def _agent_info_metrics(self) -> _AgentInfoMetrics:
        """Return cached sase-agent status and headline counts.

        The unread slot shares the bulk-ack predicate (see
        ``._unread_bulk_scope``): every loaded unread terminal agent node
        across all Agents tabs, including collapsed clans and tribes and
        off-tab query rows, so the ``,u`` toast count always equals the
        header count. The remaining slots stay scoped to the active tab.
        """
        from ._roster_generation import get_roster_generation
        from ._tab_scope import current_agent_tab_scope_token
        from ._unread_bulk_scope import (
            bulk_ack_roster_universe,
            is_bulk_ack_unread_target,
        )
        from ._unread_set_generation import get_unread_set_generation

        panel_index = self._agent_panel_index()  # type: ignore[attr-defined]
        # Phase ``tick-compare-skip``: the key is O(1). The roster
        # generation covers every ``_agents`` / ``_agents_with_children``
        # assignment (via ``set_agents_roster``) and every in-place agent
        # status mutation (via ``notify_roster_status_mutation``); the
        # unread generation covers every ``_unread_completed_agent_ids``
        # mutation. The list identity/length slots catch a replacement or
        # in-place reshape even if a bump were missed, and the tab-scope
        # plus grouping slots catch structural view changes that leave the
        # roster untouched. The per-second ``bulk_ack_roster_universe``
        # walk and unread-set freeze only run on a real miss.
        agents = self._agents
        query_result = getattr(self, "_agents_query_result", None) or ()
        with_children = getattr(self, "_agents_with_children", None) or ()
        cache_key = (
            get_roster_generation(self),
            get_unread_set_generation(self),
            id(agents),
            len(agents),
            len(query_result),
            len(with_children),
            current_agent_tab_scope_token(self),
            bool(getattr(self, "_agent_panels_grouped", False)),
        )
        cached = getattr(self, "_agent_info_metrics_cache", None)
        if cached is not None and cached[0] == cache_key:
            return cached[1]  # type: ignore[return-value]

        unread_ids: set[tuple[AgentType, str, str | None]] = getattr(
            self, "_unread_completed_agent_ids", set()
        )
        bulk_universe = bulk_ack_roster_universe(self)

        visible_top_level_agents = [
            self._agents[i] for i in panel_index.non_child_indices
        ]
        hidden_starting_agents = [
            self._agents[i] for i in panel_index.hidden_starting_indices
        ]
        named_proc_count = sum(
            1 for agent in visible_top_level_agents if agent.is_named_proc
        )
        projected = sase_agent_status_counts(
            visible_top_level_agents,
            unread_ids,
        )
        unread_count = sum(
            1 for agent in bulk_universe if is_bulk_ack_unread_target(agent, unread_ids)
        )
        starting_count = len(hidden_starting_agents)
        lane_total = projected.total + starting_count
        metrics = _AgentInfoMetrics(
            unread=unread_count,
            asking=projected.stopped,
            running=projected.running,
            waiting=projected.waiting,
            failed=projected.failed,
            read=projected.done,
            sase_agent_count=lane_total,
            starting=starting_count,
            named_procs=named_proc_count,
            monitoring=projected.monitoring,
        )
        self._agent_info_metrics_cache = (cache_key, metrics)
        return metrics

    def _selected_agent_neighbor_count(self, current_agent: Agent | None) -> int:
        """Return the reachable neighbor/descendant count for the focused row."""
        if current_agent is None:
            return 0
        if getattr(self, "_current_group_key", None) is not None:
            return 0
        if not (0 <= self.current_idx < len(self._agents)):
            return 0
        index_getter = getattr(self, "_agent_neighbor_index", None)
        if not callable(index_getter):
            return 0
        index = index_getter()
        return int(
            index.neighbor_count(self.current_idx)
            + index.ancestor_count(self.current_idx)
            + index.descendant_count(self.current_idx)
        )

    def _selected_agent_tmux_choice_count(self, current_agent: Agent | None) -> int:
        """Return the cached tmux chooser target count for the focused agent.

        Reads only the in-memory opened-workspace cache (no marker I/O); a
        return value of ``0`` keeps the footer's plain ``tmux`` label.
        """
        getter = getattr(self, "cached_agent_tmux_choice_count", None)
        if not callable(getter):
            return 0
        return int(getter(current_agent))

    def _agents_info_panel_query_display(
        self,
    ) -> tuple[str, Any | None, tuple[int, int] | None]:
        """Return ``(plain_query, highlighted_rich_text, match_count)``.

        With no active query, ``highlighted_rich_text`` and ``match_count``
        are ``None``. With a non-empty query, the canonical query is rendered
        with the shared profile syntax highlighting plus the last known
        ``(matched, loaded)`` pair -- the live preview count while the
        FilterBar is open, else the last committed count.
        """
        session_open = getattr(self, "_agents_filter_session_open", False)
        display_query = (
            self._agents_live_preview_query  # type: ignore[attr-defined]
            if session_open
            else self._agent_search_query
        )
        if not display_query.strip():
            return display_query, None, None

        from ....query.profile_highlighting import highlight_query
        from ....query.profile_reference import canonical_query_for_profile
        from ....query.profile_reference_support import ProfileQueryError
        from ...models.agent_live_query_engine import agents_live_query_profile

        profile = agents_live_query_profile()
        try:
            canonical = canonical_query_for_profile(display_query, profile)
        except ProfileQueryError:
            return display_query, None, None

        match_count = (
            getattr(self, "_agents_filter_match_count", None)
            if session_open
            else getattr(self, "_agents_committed_match_count", None)
        )
        return display_query, highlight_query(canonical, profile), match_count

    def _update_agents_info_panel_impl(self) -> None:
        from textual.css.query import NoMatches

        from ...widgets import AgentDetail, AgentInfoPanel, AgentLoadIndicator

        try:
            agent_info_panel = self.query_one("#agent-info-panel", AgentInfoPanel)  # type: ignore[attr-defined]
        except NoMatches:
            log.debug("agents info panel update skipped: widget tree unavailable")
            return
        panel_index = self._agent_panel_index()  # type: ignore[attr-defined]
        # ``selectable_total`` drives position semantics (rendered/selectable
        # top-level roots), while the sase-agent total also includes hidden
        # top-level STARTING lanes.
        selectable_total = panel_index.non_child_total
        position = (
            panel_index.non_child_position(self.current_idx) if self._agents else 0
        )
        metrics = self._agent_info_metrics()
        from ._grouping import _MODE_LABELS

        grouping_mode = _MODE_LABELS.get(
            self._grouping_mode.name, self._grouping_mode.name
        )
        panel_layout_label = ""
        try:
            from ...models.agent_panel_layout import (
                AgentPanelLayout,
                layout_info_row_label,
            )
            from ._panel_layout import effective_panel_layout_for_owner

            effective_layout = effective_panel_layout_for_owner(self)
            if effective_layout is not AgentPanelLayout.SPLIT:
                panel_layout_label = layout_info_row_label(effective_layout)
        except Exception:
            panel_layout_label = ""
        runner_capacity = getattr(
            self, "_agent_runner_capacity", _NEUTRAL_RUNNER_CAPACITY
        )
        try:
            agent_load_indicator = self.query_one(  # type: ignore[attr-defined]
                "#agent-load-indicator", AgentLoadIndicator
            )
        except NoMatches:
            log.debug("agents load indicator update skipped: widget tree unavailable")
        else:
            from sase.core.agent_tab import AgentTabKey
            from sase.core.local_machine import local_machine_label

            from ._tab_scope import current_agent_tab_scope

            tab_scope = current_agent_tab_scope(self)
            remote_tab = isinstance(tab_scope, AgentTabKey) and tab_scope.kind in (
                "machine",
                "unresolved_machine",
            )
            try:
                machine_label = local_machine_label()
            except Exception:
                machine_label = None
            agent_load_indicator.update_load(
                runner_capacity.effective_limit,
                runner_capacity.occupied_capacity,
                getattr(runner_capacity, "holders", ()),
                source=getattr(runner_capacity, "source", "estimate"),
                report_age_seconds=getattr(runner_capacity, "report_age_seconds", None),
                accounting_valid=getattr(runner_capacity, "accounting_valid", None),
                over_limit=getattr(runner_capacity, "over_limit", None),
                scan_current=getattr(runner_capacity, "scan_current", None),
                limit_provenance=getattr(runner_capacity, "limit_provenance", None),
                machine_label=machine_label,
                running_nodes=metrics.running,
                monitoring_nodes=metrics.monitoring,
                remote_tab=remote_tab,
                known_occupied=getattr(
                    runner_capacity, "known_occupied_capacity", None
                ),
                report=getattr(self, "_machine_capacity_report", None),
            )
        display_query, query_rich, match_count = self._agents_info_panel_query_display()
        from ._loading_disk_viewport import current_agents_history_query_key

        # Roster-loading flag: at least one agents load has applied and the
        # roster-complete latch does not match the current committed query.
        # It clears on the apply that sets the latch.
        roster_loading = bool(
            getattr(self, "_agents_applied_query_key", None) is not None
            and getattr(self, "_agents_roster_complete_query_key", None)
            != current_agents_history_query_key(self)
        )
        from ...widgets.decks.layout import SidebarMode as _SidebarMode

        sidebar_mode_value: object = _SidebarMode.EXPANDED
        try:
            agent_detail = self.query_one("#agent-detail-panel", AgentDetail)  # type: ignore[attr-defined]
        except NoMatches:
            agent_detail = None
        if agent_detail is not None:
            try:
                sidebar_mode_value = agent_detail.sidebar_mode  # type: ignore[attr-defined]
            except Exception:
                pass
        update_state = getattr(agent_info_panel, "update_state", None)
        if callable(update_state):
            from ...models.agent_stranded import surfaced_stranded_count

            update_state(
                position=position,
                total=selectable_total,
                unread=metrics.unread,
                asking=metrics.asking,
                running=metrics.running,
                monitoring=metrics.monitoring,
                waiting=metrics.waiting,
                failed=metrics.failed,
                read=metrics.read,
                sase_agent_count=metrics.sase_agent_count,
                starting=metrics.starting,
                named_proc_count=metrics.named_procs,
                stranded_count=surfaced_stranded_count(
                    getattr(self, "_agents_with_children", None) or self._agents,
                    self,
                ),
                countdown=self._countdown_remaining,
                interval=self.refresh_interval,
                search_query=display_query,
                search_query_seeded=bool(
                    getattr(self, "_agent_search_query_seeded", False)
                ),
                search_query_rich=query_rich,
                search_query_match_count=match_count,
                roster_loading=roster_loading,
                grouping_mode=grouping_mode,
                runner_queue_count=runner_capacity.queued_count,
                queue_lanes=runner_capacity.queue_lanes,
                sidebar_mode=sidebar_mode_value,
                panel_layout=panel_layout_label,
            )
            return

        agent_info_panel.update_position(position, selectable_total)
        update_runner_queue_count = getattr(
            agent_info_panel, "update_runner_queue_count", None
        )
        if callable(update_runner_queue_count):
            update_runner_queue_count(
                runner_capacity.queued_count, runner_capacity.queue_lanes
            )
        update_count_kwargs: dict[str, int] = {"starting": metrics.starting}
        update_count_parameters = signature(
            agent_info_panel.update_agent_counts
        ).parameters
        if "named_procs" in update_count_parameters:
            update_count_kwargs["named_procs"] = metrics.named_procs
        running_slot = metrics.running
        if "monitoring" in update_count_parameters:
            update_count_kwargs["monitoring"] = metrics.monitoring
        else:
            # An older target has one running slot, so it keeps the combined
            # count rather than losing the monitoring agents.
            running_slot += metrics.monitoring
        if "stranded_count" in update_count_parameters:
            from ...models.agent_stranded import surfaced_stranded_count

            update_count_kwargs["stranded_count"] = surfaced_stranded_count(
                getattr(self, "_agents_with_children", None) or self._agents,
                self,
            )
        agent_info_panel.update_agent_counts(
            metrics.unread,
            metrics.asking,
            running_slot,
            metrics.waiting,
            metrics.failed,
            metrics.read,
            metrics.sase_agent_count,
            **update_count_kwargs,
        )
        agent_info_panel.update_countdown(
            self._countdown_remaining, self.refresh_interval
        )
        agent_info_panel.update_search_query(
            display_query,
            seeded=bool(getattr(self, "_agent_search_query_seeded", False)),
            rich=query_rich,
            match_count=match_count,
            roster_loading=roster_loading,
        )
        agent_info_panel.update_grouping_mode(grouping_mode)
        update_panel_layout = getattr(agent_info_panel, "update_panel_layout", None)
        if callable(update_panel_layout):
            update_panel_layout(panel_layout_label)
