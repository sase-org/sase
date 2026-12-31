"""Shared type declarations for the agent loading mixins."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Set as AbstractSet
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from ....patch import Patch
from ._loading_compute import (
    PreparedApplyBoundary,
    PreparedApplyData,
    PreparedApplySnapshot,
    PreparedFinalizePlan,
)
from ._loading_helpers import TabName

if TYPE_CHECKING:
    from sase.ace.query.types import QueryExpr
    from ...models import Agent
    from ...models.agent import AgentType
    from ...models.agent_content_search import (
        AgentContentSearchCache,
        AgentContentSearchIndex,
    )
    from ...models.agent_group_fold import AgentGroupFoldRegistry
    from ...models.agent_live_query_engine import (
        AgentsHistoryQueryKey,
        AgentsLiveQueryFacade,
    )
    from ...models.agent_loader import AgentLoadState
    from ...models.agent_runner_slots import RunnerCapacitySnapshot
    from ...models.agent_tab_index import AgentTabIndex
    from ...models.fold_state import FoldStateManager
    from ...models.fold_state import FoldLevel
    from ...util.nav_gate import NavigationGate
    from ._loading_disk_support import ExternalDismissalMergeResult
    from sase.core.agent_tab import AgentTabKey
    from sase.current_project import CurrentProject

AgentIdentity = tuple[Any, str, str | None]
ArtifactIndexMaintenanceRequest = tuple[
    set[AgentIdentity],
    set[AgentIdentity] | None,
    bool,
    str,
]


class AgentLoadingStateMixin:
    """Attribute declarations shared by the narrow loading mixins.

    AceApp initializes these attributes at runtime. Keeping the declarations
    in one base avoids repeating the same long annotation block across the
    split loading implementation modules.
    """

    # Patch state
    patches: list[Patch]
    current_idx: int
    current_tab: TabName
    refresh_interval: int
    hide_non_run_agents: bool
    _agents: list[Agent]
    _agents_with_children: list[Agent]
    _agents_capacity_with_children: list[Agent]
    _agent_runner_capacity: RunnerCapacitySnapshot
    _agents_capacity_generation: int
    _agents_capacity_applied_generation: int
    _agents_capacity_refresh_running: bool
    _agents_capacity_refresh_pending: bool
    _agents_capacity_refresh_pending_source: str
    _agents_capacity_refresh_async_tasks: set[asyncio.Task[None]]
    _agents_last_idx: int
    _agents_last_identity: tuple[AgentType, str, str | None] | None
    _has_always_visible: bool
    _hidden_count: int
    _hideable_agents: list[Agent]

    # Fold state for workflow steps
    _fold_manager: FoldStateManager
    _fold_counts: dict[str, tuple[int, int]]

    # Per-group collapse state for the Agents-tab two-level grouping tree.
    # Always points to the active mode's slot in
    # ``_group_fold_registries`` (see startup.py).
    _group_fold_registry: AgentGroupFoldRegistry

    # Agent completion tracking for notifications
    _dismissed_agents: set[tuple[AgentType, str, str | None]]
    _dismissed_agents_disk_signature: tuple[int, int] | None
    _dismissed_agents_disk_identities: set[tuple[AgentType, str, str | None]]
    _dismissed_agents_disk_signature_initialized: bool
    _dismissed_agent_objects: list[Agent]
    _revived_agent_raw_suffixes: set[str]
    _unread_completed_agent_ids: set[tuple[AgentType, str, str | None]]
    _manual_unread_agent_ids: set[tuple[AgentType, str, str | None]]
    _agent_display_status_by_identity: dict[tuple[AgentType, str, str | None], str]
    _agent_info_metrics_cache: tuple[Any, ...] | None

    # Transient status overrides for optimistic response state.
    _agent_status_overrides: dict[tuple[AgentType, str, str | None], str]
    # Short-lived arrival status overlays installed by the completion poll.
    _agents_arrival_status_overlays: dict[tuple[AgentType, str, str | None], Any]

    # Agent search/filter query
    _agent_search_query: str
    _agent_search_query_seeded: bool
    _agent_search_query_seed_attempted: bool
    _agent_search_query_generation: int
    _agent_content_search_cache: AgentContentSearchCache
    _agent_content_search_index: AgentContentSearchIndex | None
    _agent_content_search_source_generation: int
    _agent_content_search_refresh_generation: int
    _agent_content_search_refresh_task: asyncio.Task[None] | None
    # Cached (raw_query, parsed_ast) so re-renders re-use the parse. ``None``
    # AST means an empty query (no filter). The cache is invalidated whenever
    # the raw query string changes.
    _agent_query_cache: tuple[str, QueryExpr | None] | None
    # Last parse error message (for the modal to surface). ``None`` means the
    # current query parsed cleanly or is empty.
    _agent_query_parse_error: str | None
    # Cached mask facade from the last successful agents-live engine
    # evaluation (sase-zf.2), reused by the in-memory sync refilter path.
    # ``None`` under the legacy dialect or before the first evaluation lands.
    _agents_live_query_facade: AgentsLiveQueryFacade | None
    # Tab-independent committed query result plus the active-tab scope
    # stage (scope-stage phase). The scoped ``_agents`` view derives from
    # ``_agents_query_result`` without I/O; ``None`` index means the flag
    # is off (or the view config failed and the scope stays fail-open).
    _agents_query_result: list[Agent]
    _active_agent_tab: AgentTabKey
    _agent_tab_index: AgentTabIndex | None
    # ``(matched, loaded)`` for the last committed query, rendered by the
    # info-panel readout (sase-zf.4). ``None`` when idle with no filter.
    _agents_committed_match_count: tuple[int, int] | None

    # Auto-hiding FilterBar editing session (sase-zf.4). See
    # ``AgentsFilterBarSessionMixin`` for the full state machine.
    _agents_filter_session_open: bool
    _agents_live_preview_query: str
    _agents_filter_query_error: str | None
    _agents_live_preview_facade: AgentsLiveQueryFacade | None
    _agents_filter_match_count: tuple[int, int] | None

    # Loading guard
    _agents_loading: bool
    # Startup loading indicator flag: flipped to True once the first async
    # load completes; remains True forever afterward.
    _agents_first_load_done: bool
    # Last-request-wins coalescing: set when a refresh is requested while
    # another one is already running. The in-flight refresh re-schedules
    # itself once it finishes so the final UI state reflects disk state
    # after the last trigger.
    _agents_refresh_pending: bool
    _agents_refresh_pending_source: str
    _agents_refresh_pending_full_history: bool
    _agents_refresh_pending_full_history_reason: str | None
    _agents_refresh_pending_revalidate_index: bool
    _agents_refresh_pending_callbacks: list[Callable[[], None]]
    _agents_refresh_scheduled: bool
    _agents_refresh_scheduled_source: str
    _agents_refresh_scheduled_full_history: bool
    _agents_refresh_scheduled_full_history_reason: str | None
    _agents_refresh_scheduled_revalidate_index: bool
    _agents_refresh_active_source: str
    _agents_refresh_async_tasks: set[asyncio.Task[None]]
    _manual_refresh_witness_before: dict[Any, Any] | None
    _manual_refresh_witness_context: dict[str, Any] | None
    _manual_refresh_witness_tasks: set[asyncio.Task[None]]
    _agents_artifact_delta_scheduled: Any | None
    _agents_artifact_delta_pending: Any | None
    # Loader self-healing cleanup runs independently after row application.
    # A burst keeps only the latest pending request and runs one trailing pass.
    _loader_cleanup_running: bool
    _loader_cleanup_pending: bool
    _loader_cleanup_pending_request: (
        tuple[
            set[tuple[AgentType, str, str | None]],
            list[Agent],
            str,
            str,
        ]
        | None
    )
    _loader_cleanup_async_tasks: set[asyncio.Task[None]]
    # Dead-supervisor monitor settlement runs independently after the load
    # is served. A burst keeps only a trailing pass so one TUI cannot
    # overlap reconcile writes.
    _monitor_reconcile_running: bool
    _monitor_reconcile_pending: bool
    _monitor_reconcile_pending_source: str
    _monitor_reconcile_async_tasks: set[asyncio.Task[None]]
    _monitor_reconcile_backstop_timer: object | None
    _monitor_reconcile_backstop_source: str
    # Sticky deferred Tier 2 reconcile state. ``_pending`` is True while
    # the last load reported incomplete history and a full-history pass
    # has not yet been scheduled; ``_armed_mono`` is the monotonic time
    # at which the flag was first set, used by the idle-tick trigger.
    _agents_history_reconcile_pending: bool
    _agents_history_reconcile_armed_mono: float
    # Input-quiet threshold armed with the pending Tier 2 reconcile. Repair
    # arming on a complete roster uses the 30 s default; roster-completion
    # arming while partial uses the 2 s short threshold. Re-arming may only
    # lower it.
    _agents_history_reconcile_quiet_s: float
    # Cached Tier 1 index reads are backed by an off-critical-path
    # revalidating query at a longer cadence than ordinary auto-refresh.
    _agents_index_revalidate_pending: bool
    _agents_index_revalidate_armed_mono: float
    _agents_index_revalidate_last_mono: float
    # Source-aware debounce gate for ``request_agents_refresh``: True while
    # a debounce timer is armed so a burst of fan-out spawn callbacks
    # collapses into a single deferred ``_schedule_agents_async_refresh``.
    _agents_refresh_debounce_armed: bool
    _agents_refresh_debounce_source: str
    _agents_viewport_last_requested_limit: int
    _artifact_index_maintenance_running: bool
    _artifact_index_maintenance_pending: bool
    _artifact_index_maintenance_pending_request: ArtifactIndexMaintenanceRequest | None
    _artifact_index_maintenance_last_mono: float
    _artifact_index_tier_maintenance_requested: bool
    _artifact_index_schema_rebuild_in_flight: bool
    _artifact_index_schema_bypass: bool
    _dismissed_index_sync_pending_after_schema_rebuild: bool
    _dirty_agent_artifact_dirs: tuple[Path, ...]
    _dirty_agent_artifact_fallback_reason: str | None
    # Per-in-flight-agent marker (mtime_ns, size) cache used by the
    # countdown-tick status-transition poll. Each tuple slot is ``None`` when
    # that marker was absent on the previous poll.
    _inflight_poll_marker_cache: dict[
        tuple[tuple[AgentType, str, str | None], str],
        tuple[tuple[int, int] | None, ...],
    ]
    _inflight_poll_scheduled: bool
    # Roster-keyed memo of the poll's candidates; see
    # ``_loading_refresh_polling._InFlightCandidateMemo``.
    _inflight_poll_candidate_memo: Any
    # Visible-list memo for the wrapping terminal-dir stat batch; see
    # ``_loading_refresh_terminal_poll._TerminalPollMemo``.
    _terminal_poll_candidate_memo: Any

    # Navigation gate (set up in startup.py). Used to defer the post-await
    # apply/render leg of `_run_agents_async_refresh` while the user is
    # mid j/k burst — the same protection `_on_artifact_change` and
    # `_on_auto_refresh` already apply to their refresh triggers.
    _nav_gate: NavigationGate
    _agent_load_state: AgentLoadState | None
    _agents_provider_snapshot: object | None
    _agents_index_repair_notice_key: tuple[str | None, str | None] | None
    _agents_seen_complete_history: bool
    _agents_complete_history_query_key: AgentsHistoryQueryKey | None
    # Committed-query key of the last applied load (the cached roster's query).
    _agents_applied_query_key: AgentsHistoryQueryKey | None
    # Committed-query key of the last applied roster-complete load. A
    # viewport window is only used when this matches the current query key:
    # the first load, a committed-query change, and recovery after a
    # partial replacement all read the whole visible inbox as a baseline.
    _agents_roster_complete_query_key: AgentsHistoryQueryKey | None
    # One revalidated load per run of ignored same-query bounded zeros.
    _agents_empty_ignored_revalidated: bool
    _agents_repro_capture: object | None

    def _capture_agents_apply_selection(
        self,
    ) -> tuple[bool, tuple[AgentType, str, str | None] | None]:
        """Capture the live Agents-tab selection for the apply seam.

        Returns ``(on_agents_tab, selected_identity)`` using the current
        ``current_idx`` on the Agents tab or ``_agents_last_identity`` off
        it. Call synchronously with no await before the apply so navigation
        made during a slow load survives via the finalize stale-token check.
        """
        on_agents_tab = self.current_tab == "agents"
        selected_identity: tuple[AgentType, str, str | None] | None = None
        if on_agents_tab and self._agents and 0 <= self.current_idx < len(self._agents):
            selected_identity = self._agents[self.current_idx].identity
        elif not on_agents_tab:
            selected_identity = getattr(self, "_agents_last_identity", None)
        return on_agents_tab, selected_identity

    def _apply_loaded_agents_prepared(
        self,
        prep: PreparedApplyData,
        *,
        on_agents_tab: bool,
        selected_identity: tuple[AgentType, str, str | None] | None,
        load_state: AgentLoadState | None = None,
        persist_dismissed_changes: bool,
        removed_dismissed_identities: set[tuple[AgentType, str, str | None]]
        | None = None,
        incomplete_merge_already_applied: bool = False,
        precomputed_boundary: PreparedApplyBoundary | None = None,
        precomputed_fold_levels: dict[str, FoldLevel] | None = None,
        effective_runner_limit: int | None = None,
    ) -> None:
        raise NotImplementedError

    def _make_prepared_apply_snapshot(
        self,
        *,
        on_agents_tab: bool,
        selected_identity: tuple[AgentType, str, str | None] | None,
        load_state: AgentLoadState | None,
    ) -> PreparedApplySnapshot:
        raise NotImplementedError

    def _apply_loaded_agents(
        self,
        all_agents: list[Agent],
        dismissed_from_loader: list[Agent],
        on_agents_tab: bool,
        selected_identity: tuple[AgentType, str, str | None] | None,
        load_state: AgentLoadState | None = None,
        effective_runner_limit: int | None = None,
        dismissed_bundle_snapshot: AbstractSet[tuple[AgentType, str, str | None]]
        | None = None,
    ) -> None:
        raise NotImplementedError

    def _should_seed_agent_search_query(self) -> bool:
        raise NotImplementedError

    def _maybe_seed_agent_search_query(self, current: CurrentProject | None) -> bool:
        raise NotImplementedError

    def _merge_external_dismissals(self) -> None:
        raise NotImplementedError

    def _external_dismissal_merge_result(
        self,
        dismissed_snapshot: set[tuple[AgentType, str, str | None]],
    ) -> ExternalDismissalMergeResult | None:
        raise NotImplementedError

    def _apply_external_dismissal_merge(
        self, result: ExternalDismissalMergeResult | None
    ) -> None:
        raise NotImplementedError

    async def _prepare_agent_content_search_index_async(
        self,
        agents: list[Agent],
    ) -> AgentContentSearchIndex | None:
        raise NotImplementedError

    async def _prepare_agent_content_search_index_patched_async(
        self,
        published_agents: list[Agent],
        affected_identities: set | frozenset,
        previous: AgentContentSearchIndex | None,
    ) -> AgentContentSearchIndex | None:
        raise NotImplementedError

    def _schedule_loader_cleanup(
        self,
        dismissed_snapshot: set[tuple[AgentType, str, str | None]],
        dismissed_from_loader: list[Agent],
        *,
        source: str,
        load_kind: str,
    ) -> None:
        raise NotImplementedError

    def _schedule_monitor_reconcile(self, *, source: str, force: bool = False) -> None:
        del source, force
        raise NotImplementedError

    def _record_slow_loader_stages(
        self,
        *,
        source: str,
        load_kind: str,
        stages: dict[str, float],
        disk_substages: dict[str, float] | None = None,
        **fields: Any,
    ) -> None:
        raise NotImplementedError

    async def _load_agents_async(
        self,
        *,
        full_history: bool = False,
        source: str = "unknown",
        index_freshness: Literal["revalidate", "cached"] = "cached",
        full_history_reason: str | None = None,
    ) -> bool:
        raise NotImplementedError

    def _load_agents(
        self,
        *,
        full_history: bool = False,
        source: str = "sync_load",
        index_freshness: Literal["revalidate", "cached"] = "cached",
    ) -> None:
        raise NotImplementedError

    def _schedule_artifact_index_maintenance(
        self,
        *,
        dismissed: Iterable[tuple[Any, str, str | None]],
        added: Iterable[tuple[Any, str, str | None]] | None = None,
        force: bool = False,
        source: str = "unknown",
    ) -> None:
        raise NotImplementedError

    async def _load_agent_artifact_delta_async(
        self,
        artifact_dirs: list[Path],
        *,
        source: str = "unknown",
        deleted_artifact_dirs: list[Path] | None = None,
    ) -> bool:
        raise NotImplementedError

    def _finalize_agent_list(
        self,
        on_agents_tab: bool,
        selected_identity: tuple[AgentType, str, str | None] | None,
        *,
        save_unfiltered: bool,
        fold_filter_already_applied: bool = False,
        prior_pos: int | None = None,
        precomputed_plan: PreparedFinalizePlan | None = None,
        previous_agents: list[Agent] | None = None,
        refresh_display: bool = True,
    ) -> None:
        raise NotImplementedError
