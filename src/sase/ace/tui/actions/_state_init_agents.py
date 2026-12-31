"""Agent, panel, fold, and notification state for ACE startup."""

from __future__ import annotations

import asyncio
import signal
from collections import OrderedDict
from collections.abc import Callable
from types import FrameType
from typing import TYPE_CHECKING, Any, Literal

from textual.timer import Timer
from textual.worker import Worker

from .agents._remote_attention import FLEET_ATTENTION_INVENTORY_NETWORK_REFRESH_SECONDS
from ..models.agent_runner_slots import RunnerCapacitySnapshot
from ..models.fold_state import FoldStateManager, SectionFoldStateManager

if TYPE_CHECKING:
    from sase.ace.query.types import QueryExpr as AgentQueryExpr
    from ..models import Agent
    from ..models.agent import AgentType
    from ..models.agent_fold_persistence import AgentsFoldStateSnapshot
    from ..models.agent_loader import AgentLoadState
    from ..models.agent_panels import PanelFoldSweepRecord, PanelIsolationRevert
    from ..widgets.prompt_panel._member_roster import (
        MemberJumpContainerIdentity,
        MemberJumpMap,
    )
    from .agents._fold_persistence import AgentFoldIntent
    from .agents._panel_hint_folding import FoldHintTarget
    from sase.core.agent_group_archive_wire import SavedAgentGroupWire


def init_agent_state(self: Any) -> None:
    """Initialize agent loading, grouping, panel, and notification state."""
    # Tab state - track position in each tab
    self._patches_last_idx = 0
    self._patches_last_name = None
    self._agents_last_idx = 0
    self._agents_last_identity = None
    # Roster generation for the cached projection index
    # (``_roster_generation``): bumped on every roster assignment and
    # in-place status mutation. Initialised here; all later assignments
    # go through ``set_agents_roster``.
    self._agents_roster_generation = 0
    self._agents_tribe_assignment_generation = 0
    self._agent_node_projection_index_cache = {}
    self._agents = []
    # Tab-independent committed query result plus the active-tab scope
    # stage (scope-stage phase). The scoped `_agents` view is derived from
    # `_agents_query_result` without I/O; every direct `_agents` mutation
    # goes through `_remove_agents_from_views` so a later tab switch cannot
    # resurrect a removed row.
    self._agents_query_result = []
    from sase.core.agent_tab import DEFAULT_AGENT_TAB_KEY

    self._active_agent_tab = DEFAULT_AGENT_TAB_KEY
    self._agent_tab_index = None
    # Per-tab memory plus the tab-state-keys switch state (phase
    # sase-1bc.6.1.3): selection/panel/scroll memory keyed by tab, the
    # emptied-tab latch, known strip labels, the previous catalog keys for
    # latch detection, startup/persisted selection gates, and the
    # coalesced off-thread persistence writer.
    self._agent_tab_memory = {}
    self._agent_tab_latched_key = None
    self._agent_tab_known_labels = {}
    self._agent_tab_prev_catalog_keys = ()
    self._agent_tabs_reconciled_once = False
    self._agent_tabs_user_switched = False
    self._agent_tab_load_started = False
    self._agent_tab_load_resolved = False
    self._agent_tab_loaded_key = None
    self._agent_tab_load_worker = None
    self._agent_tab_save_pending = None
    self._agent_tab_save_task = None
    self._agent_tab_save_generation = 0
    self._agent_tab_save_completed_generation = 0
    self._agent_tab_strip_signature = None
    self._agents_capacity_with_children = []
    self._agents_local_with_children = []
    self._agents_local_visible = []
    from ..models.fleet_agents import FleetRowsProjection

    self._agents_fleet_projection = FleetRowsProjection()
    self._agents_fleet_applied_projection_signature = None
    self._agents_fleet_rows = []
    self._agents_fleet_focus_rows = []
    self._agents_dispatch_provisional_rows = {}
    self._dispatch_launch_prompt_to_operation = {}
    self._agents_fleet_async_tasks = set()
    self._agents_fleet_refresh_generation = 0
    self._agents_fleet_refresh_pending = False
    self._agents_fleet_refresh_pending_source = "unknown"
    self._agents_fleet_hint_deferred_apply = None
    self._agents_fleet_loading = False
    self._agents_fleet_available = False
    self._agents_fleet_last_error = None
    self._fleet_attention_inventory_refresh_running = False
    self._fleet_attention_inventory_refresh_scheduled = False
    self._fleet_attention_inventory_refresh_pending = False
    self._fleet_attention_inventory_pending_cache_only = None
    self._fleet_attention_inventory_running_cache_only = None
    self._fleet_attention_inventory_scheduled_cache_only = True
    self._fleet_attention_inventory_coalesced_requests = 0
    self._fleet_attention_inventory_completed_counters = {}
    self._fleet_attention_inventory_last_error = None
    self._fleet_attention_inventory_last_network_mono = 0.0
    self._fleet_attention_inventory_network_refresh_seconds = (
        FLEET_ATTENTION_INVENTORY_NETWORK_REFRESH_SECONDS
    )
    self._agent_runner_capacity = RunnerCapacitySnapshot()
    self._agents_queue_detail_seen = None
    self._agent_runner_capacity_estimate = RunnerCapacitySnapshot()
    self._agents_capacity_generation = 0
    self._agents_capacity_applied_generation = 0
    self._agents_capacity_refresh_running = False
    self._agents_capacity_refresh_pending = False
    self._agents_capacity_refresh_pending_source = "unknown"
    self._agents_capacity_refresh_async_tasks = set()
    self._machine_capacity_report = None
    self._machine_capacity_report_generation = 0
    self._machine_capacity_report_mono = 0.0
    self._agents_capacity_last_applied_inputs = None
    self._machine_capacity_observed_token = None
    self._machine_capacity_refresh_generation = 0
    self._machine_capacity_refresh_scheduled = False
    self._machine_capacity_refresh_running = False
    self._machine_capacity_refresh_pending = False
    self._machine_capacity_feed_timer = None
    self._machine_capacity_feed_tasks = set()
    self._capacity_telemetry_tasks = set()
    self._capacity_gauge_telemetry_signature = None
    self._capacity_gauge_telemetry_mono = 0.0
    self._capacity_drift_last_comparison = None
    self._capacity_drift_consecutive = 0
    self._capacity_drift_signature = None
    self._capacity_drift_telemetry_mono = 0.0
    self._agents_capacity_estimate_generation = 0
    self._agents_loading = False
    self._proc_generation = 0
    self._agents_refresh_pending = False
    self._agents_refresh_pending_source = "unknown"
    self._agents_refresh_pending_full_history = False
    self._agents_refresh_pending_full_history_reason = None
    self._agents_refresh_pending_revalidate_index = False
    self._agents_refresh_pending_callbacks = []
    self._agents_refresh_scheduled = False
    self._agents_refresh_scheduled_source = "unknown"
    self._agents_refresh_scheduled_full_history = False
    self._agents_refresh_scheduled_full_history_reason = None
    self._agents_refresh_scheduled_revalidate_index = False
    self._agents_refresh_active_source = "unknown"
    self._agents_refresh_async_tasks = set()
    self._manual_refresh_witness_before = None
    self._manual_refresh_witness_context = None
    self._manual_refresh_witness_tasks = set()
    self._agents_viewport_last_requested_limit = 0
    self._agents_artifact_delta_scheduled = None
    self._agents_artifact_delta_pending = None
    self._loader_cleanup_running = False
    self._loader_cleanup_pending = False
    self._loader_cleanup_pending_request = None
    self._loader_cleanup_async_tasks = set()
    self._monitor_reconcile_running = False
    self._monitor_reconcile_pending = False
    self._monitor_reconcile_pending_source = "unknown"
    self._monitor_reconcile_scheduled_signature = None
    self._monitor_reconcile_inflight_signature = None
    self._monitor_reconcile_completed_signature = None
    self._monitor_reconcile_completed_mono = 0.0
    self._monitor_reconcile_async_tasks = set()
    self._monitor_reconcile_backstop_timer = None
    self._monitor_reconcile_backstop_source = "unknown"
    self._startup_telemetry_async_tasks = set()
    self._agents_refresh_debounce_armed = False
    self._agents_refresh_debounce_source = "unknown"
    self._agents_index_revalidate_pending = False
    self._agents_index_revalidate_armed_mono = 0.0
    self._agents_index_revalidate_last_mono = 0.0
    self._artifact_index_maintenance_running = False
    self._artifact_index_maintenance_pending = False
    self._artifact_index_maintenance_pending_request = None
    self._artifact_index_maintenance_last_mono = 0.0
    self._artifact_index_tier_maintenance_requested = False
    self._artifact_index_schema_rebuild_in_flight = False
    self._artifact_index_schema_bypass = False
    self._dismissed_index_sync_pending_after_schema_rebuild = False
    # Deferred Tier 2 reconcile: set when a load arrives with
    # incomplete history. The reconcile is then triggered lazily by an
    # input-quiet tick or explicit full-history refresh action rather than
    # firing immediately at startup (see ``_loading_apply`` and
    # ``_maybe_trigger_input_quiet_tier2_reconcile``).
    self._agents_history_reconcile_pending = False
    self._agents_history_reconcile_armed_mono = 0.0
    self._agents_history_reconcile_quiet_s = 30.0
    self._agent_load_state = None
    self._agents_index_repair_notice_key = None
    self._agents_seen_complete_history = False
    self._agents_complete_history_query_key = None
    self._agents_applied_query_key = None
    self._agents_roster_complete_query_key = None
    self._agents_empty_ignored_revalidated = False
    self._agents_repro_capture = None
    self._agents_repro_auto_check_enabled = False
    self._agents_repro_auto_capture_burst_active = False
    self._agents_repro_last_invariant_failures = []
    self._agents_repro_output_dir = ""
    self._artifact_file_tmux_pane_id = None
    self._artifact_file_tmux_decoration_state = None
    self._artifact_file_tmux_open_in_flight = False
    self._artifact_file_viewer_previous_sigusr1_handler = None
    # Bounded LRU; eviction happens in
    # ``_panel_artifact_files._artifact_file_cache_put`` once the cache exceeds
    # ARTIFACT_FILE_PAGE_CACHE_MAX entries.
    self._artifact_file_page_cache = OrderedDict()
    self._artifact_file_discovery_inflight = {}
    self._post_mount_background_loads_started = False
    self._patches_loading = False
    self._patches_refresh_scheduled = False
    self._patches_refresh_pending = False
    self._patches_refresh_follow_up_timer = None
    self._last_patches_reload_duration = 0.0
    self._has_always_visible = False
    self._hidden_count = 0
    self._agent_search_query = ""
    self._agent_display_last_search_query = ""
    self._agent_search_query_seeded = False
    self._agent_search_query_seed_attempted = False
    self._agent_search_query_generation = 0
    self._agents_query_restore_attempted = False
    self._agents_query_restore_task = None
    self._agents_query_restore_warning_shown = False
    self._agents_query_durable_snapshot = None
    self._agents_query_queued_snapshot = None
    self._agents_query_save_generation = 0
    self._agents_query_completed_generation = 0
    self._agents_query_save_pending = None
    self._agents_query_dirty_snapshot = None
    self._agents_query_save_task = None
    self._agents_query_last_save_warning_mono = 0.0
    self._agents_provider_snapshot = None

    # Retired parsed-query AST cache (always ``None``); kept so older
    # state shapes still initialize.
    self._agent_query_cache = None
    # Last agents-live parse error, surfaced inline by the FilterBar.
    self._agent_query_parse_error = None
    # Cached mask facade from the last successful agents-live engine
    # evaluation.
    self._agents_live_query_facade = None
    # ``(matched, loaded)`` for the last committed query.
    self._agents_committed_match_count = None

    # Auto-hiding FilterBar editing session: the live/uncommitted text and
    # its off-thread-evaluated preview facade never touch
    # ``_agent_search_query``/``_agents_live_query_facade`` until the session
    # commits.
    self._agents_filter_session_open = False
    self._agents_filter_restore_query = None
    self._agents_filter_restore_focus = None
    self._agents_live_preview_query = ""
    self._agents_filter_query_error = None
    self._agents_live_preview_facade = None
    self._agents_filter_preview_generation = 0
    self._agents_filter_preview_task = None
    self._agents_filter_match_count = None

    # Lazy cache of lowercased prompt/reply content for the `/` filter.
    # Populated only when a search query is active.
    from ..models.agent_content_search import (
        AgentContentSearchCache,
        AgentContentSearchIndex,
    )

    self._agent_content_search_cache = AgentContentSearchCache()
    self._agent_content_search_index = None
    self._agent_content_search_source_generation = 0
    self._agent_content_search_refresh_generation = 0
    self._agent_content_search_refresh_task = None

    # Fold state for nested workflow steps
    self._fold_manager = FoldStateManager()
    self._fold_counts = {}
    # Session-only metadata-panel fold state.  Individual sections inherit
    # ``panel_fold_level`` unless an action records an override here.
    self._panel_fold_overrides = SectionFoldStateManager()
    # Exact number-to-member maps emitted by rendered container rosters.
    # Digit navigation validates the selected container identity against
    # this in-memory registry before using a target.
    self._member_jump_maps = {}
    self._member_jump_pending_digit = None
    self._member_jump_pending_container_identity = None

    # Group fold: tracks per-group collapse state for the agents-tab
    # two-level grouping tree (project → name-root).  Layers *above*
    # the per-workflow fold manager — workflow folds only take effect
    # once the enclosing group is expanded.  Empty registry => every
    # group expanded (first-paint default).
    #
    # Per-mode registry: each grouping mode maintains its own fold
    # state so cycling grouping mode doesn't lose collapse intent on
    # the mode the user came from.  ``_group_fold_registry`` always
    # points at the active mode's slot; the cycle action swaps it
    # in via :meth:`_ensure_mode_registry` so existing call sites
    # (loading, folding, display) keep reading a single attribute.
    from ...grouping_strategy import (
        load_agent_grouping_mode,
        load_patch_grouping_mode,
    )
    from ..models.agent_group_fold import AgentGroupFoldRegistry
    from ..models.agent_groups import GroupingMode

    self._grouping_mode = load_agent_grouping_mode()
    self._group_fold_registries = {
        self._grouping_mode: AgentGroupFoldRegistry(),
    }
    self._group_fold_registry = self._group_fold_registries[self._grouping_mode]
    # When non-None, the user has navigated onto a group banner row
    # (only possible when that group is collapsed).  Banner-aware
    # actions look at this to target the group instead of the
    # underlying agent.
    self._current_group_key = None

    # Patches-tab grouping state (mirrors the Agents-tab attributes above
    # but with its own enum and per-mode fold registries so cycling
    # one tab cannot leak collapse intent into the other).
    # Empty registry on first paint => every group expanded.
    from ..models.group_fold import GroupFoldRegistry
    from ..models.patch_groups import PatchGroupingMode

    self._patch_grouping_mode = load_patch_grouping_mode()
    self._patch_group_fold_registries = {
        self._patch_grouping_mode: GroupFoldRegistry(),
    }
    self._patch_group_fold_registry = self._patch_group_fold_registries[
        self._patch_grouping_mode
    ]
    # Active banner focus on the Patches tab (Phase 4 will surface this on
    # navigation; Phase 3 just needs a stable attribute to clear on
    # mode cycle and pass through to ``PatchList.update_list``).
    self._current_patch_group_key = None

    # Nonblocking grouping-mode persistence state.  The cycle action
    # maintains a latest-value write per target so repeated keypresses
    # cannot leave an older mode on disk after a slower write finishes.
    self._grouping_mode_save_pending = {}
    self._grouping_mode_save_inflight = set()
    self._grouping_mode_save_active = {}

    # Tribe-driven side-panel collection. Initialized empty (@default
    # main pane only); rebuilt by ``_load_agents`` whenever the
    # agent set changes.
    from ..models.agent_panels import AgentPanelGroup, PanelKey

    self._agent_panels_grouped = False
    from ..models.agent_panel_layout import AgentPanelLayout

    self._agent_panel_layout = AgentPanelLayout.SPLIT
    self._agent_panel_layout_by_tab = {}
    self._agent_panel_layout_last_tab = None
    self._panel_group = AgentPanelGroup()
    # Whole-panel collapse state is session-scoped in-memory state whose
    # lifetime is each panel's. Group/workflow fold registries are still
    # persisted by a one-shot post-first-paint load, pre-load mutation
    # journal, and latest-generation off-thread writer.
    self._collapsed_panel_keys = set()
    self._expanded_panel_keys = set()
    # Tribe widgets mounted this session, reused when occupancy hits zero
    # under the same committed query. Never pre-mounts unseen tribes. Each key
    # maps to the agent identities that mounted it: a key retires only when
    # explicit user removals (dismiss, kill, named-proc dismiss) drop its last
    # identity, never because the roster merely stopped reporting the tribe.
    self._session_mounted_panel_identities = {}
    self._session_sticky_query = ""
    # ``H`` remembers one pre-isolation split-panel layout in memory. The
    # record is intentionally session-local and never enters fold-state
    # persistence.
    self._panel_isolation_revert = None
    # ``-`` remembers at most one sweep record per panel, so a second
    # press can reverse exactly what the first one closed.
    self._panel_fold_sweep_records = {}
    # Expanded panels use an explicit whole-panel focus bit; collapsed
    # panels imply whole-panel focus from their persisted fold state.
    self._expanded_panel_focus = False
    # Last selectable row or collapsed banner per panel, restored by ``l``
    # and Escape when descending from whole-panel focus.
    self._panel_selection_memory = {}
    # Tribe-scoped single-key fold mode (app-level ``L``). Its maps cover
    # group banners and structural/workflow row owners in the focused
    # panel, separately from file hints and apostrophe jump hints.
    self._panel_fold_hint_mode_active = False
    self._panel_fold_hint_intent = "toggle"
    self._panel_fold_hint_scope = "tribe"
    self._panel_fold_hint_snapshot = ()
    self._panel_fold_hint_to_target = {}
    self._panel_fold_target_to_hint = {}
    self._panel_fold_hint_pending_prefix = ""
    self._agents_fold_state_load_started = False
    self._agents_fold_state_load_resolved = False
    self._agents_fold_state_loaded_snapshot = None
    self._agents_fold_state_merged = False
    self._agents_fold_state_intents = []
    self._agents_fold_state_save_requested = False
    self._agents_fold_state_save_generation = 0
    self._agents_fold_state_completed_generation = 0
    self._agents_fold_state_save_pending = None
    self._agents_fold_state_save_task = None
    self._agents_fold_state_load_worker = None
    self._agents_fold_restore_needs_focus_snap = False

    # j/k navigation caches (Phase 2 of jk_navigation_reliability):
    # ``_panel_navigation_stops`` and ``panel_key_per_agent`` are
    # called several times per keystroke; memoize them so a 20-key
    # autorepeat burst rebuilds the agent tree at most once.  Cache
    # keys include the agents-list ref, ``_panel_group`` ref +
    # focused index, the fold registry's monotonic ``version``, and
    # the active grouping mode — every invalidator already mutates
    # one of those, so no explicit bumps are needed at writers.
    self._nav_stops_cache = None
    self._unread_jump_candidates_cache = None
    self._panel_keys_cache = None
    self._agent_panel_index_cache = None
    self._agent_neighbor_index_cache = None
    self._dismiss_revive_epoch = 0
    self._agent_info_metrics_cache = None

    # Agent completion tracking for notifications
    from ...dismissed_agents import (
        dismissed_agents_file_signature,
        load_dismissed_agents,
    )
    from ...dismissed_procs import load_dismissed_procs as load_dismissed_named_procs

    self._last_unread_ids = set()
    self._delivered_notification_activity_cursors = set()
    self._notification_snapshot_cache = None
    self._notification_snapshot_generation = None
    # Pending-ack fence (epic sase-1d7): the op counter and the in-flight
    # ack overlay. Entries retire against the store generation.
    self._pending_ack_op_seq = 0
    self._pending_ack_overlay = {}
    # Coalescing ack writer (epic sase-1d7 phase ack-pipeline): queued
    # (op_id, keys, identities), drained by one ack_agent_completions Rust
    # call per batch.
    self._unread_ack_queue = []
    self._unread_ack_write_in_flight = False
    self._notification_snapshot_refresh_pending = False
    self._notification_snapshot_refresh_followup = False
    self._notification_deadline_timer = None
    self._notification_deadline_epoch = None
    self._notification_poll_scheduled = False
    self._notification_poll_running = False
    self._notification_poll_pending = False
    self._unread_completed_agent_ids = set()
    self._unread_set_generation = 0
    self._has_unread_probe_cache = None
    self._manual_unread_agent_ids = set()
    self._pending_bulk_read_agent_ids = None
    self._pending_bulk_read_armed_at = None
    self._agent_display_status_by_identity = {}
    self._dismissed_agents = load_dismissed_agents()
    # Session-local removals always outrank a subsequently observed live
    # runner.  These indexes make every publication path O(rows).
    self._explicit_removals = set()
    self._explicit_removal_suffixes = set()
    self._explicit_removal_cl_suffixes = set()
    self._agents_removal_generation = 0
    self._dismissed_agents_disk_signature = dismissed_agents_file_signature()
    self._dismissed_agents_disk_identities = set(self._dismissed_agents)
    self._dismissed_agents_disk_signature_initialized = True
    # Single small JSON read. Do not prune here: ``_init_app_state`` runs
    # before first paint. StartupLoadsMixin prunes off the paint path.
    self._dismissed_named_procs = load_dismissed_named_procs()
    # The artifact-index dismissed-projection sync is deliberately NOT
    # run here: it is O(archive) on signature drift (and unbounded on
    # a corrupt index), and __init__ runs before Textual ever paints.
    # The post-mount startup worker runs it in a thread instead
    # (StartupMixin._run_dismissed_index_startup_sync).
    self._dismissed_agent_objects = []
    # The recent dismissed-agent group cache is intentionally left empty at
    # startup: the revive modal (`_revive_agent`) re-reads the recent store
    # from disk and merges it into this cache every time it opens, so a cold
    # init would only duplicate that read on the latency-sensitive cold-start
    # path. See sdd/tales/202606/recent_restore_perf_fix.md.
    self._recent_dismissed_agent_groups = []
    self._revived_agent_raw_suffixes = set()
    self._marked_agents = set()
    # Explicit mark order (the order rows were marked with ``m``); kept
    # alongside ``_marked_agents`` because a set cannot preserve the order
    # the bulk kill-and-edit prompt stack must follow.
    self._marked_agent_order = []

    # Transient status overrides for optimistic response state.
    self._agent_status_overrides = {}
    self._agents_arrival_status_overlays = {}
    self._dismiss_persistence_inflight = set()
    self._kill_persistence_inflight = set()

    # Ordering barrier between a ``,x`` cleanup proc and the replacement
    # launch it must precede; see agent_workflow/_relaunch_barrier.py.
    self._relaunch_cleanup_barriers = []
    self._relaunch_cleanup_launch_waiters = []

    # Accepted prompt submissions that have not reached the durable proc yet,
    # keyed by launch id; see agent_workflow/_pending_launch.py.
    self._pending_launches = {}

    # Plan feedback context (set when user presses 'f' in plan approval modal)
    from .agents._types import PlanFeedbackContext

    self._plan_feedback_context = None

    # Debouncer for j/k navigation detail panel updates (agents tab)
    from ..util.debounce import DetailPanelDebouncer

    self._agent_detail_debouncer = DetailPanelDebouncer(self)
