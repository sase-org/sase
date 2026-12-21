"""Runtime and refresh state initialized before sase's TUI mounts."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.macro.highlight_theme import ACE_THEME_NAME

from ...config import get_ace_page_size
from ...query import parse_query_for_profile
from ...query.limit_token import LimitTokenError, ensure_limit, extract_limit
from ...query.types import StringMatch
from ...query_profile import compiled_profile_for_builtin_pane
from ..exit_action import AceExitAction
from ..util.fs_watcher import ArtifactWatcher
from ..util.nav_gate import NavigationGate
from .update_toast import _AUTOMATIC_UPDATE_CHECK_INTERVAL_SECONDS

if TYPE_CHECKING:
    from ..app import TabName
    from ..models.agent import AgentType
    from ..modals.config_center_modal import CenterTab


def init_runtime_state(
    self: Any,
    *,
    query: str,
    refresh_interval: int,
    auto_start_axe: bool,
    restart_axe: bool,
    initial_tab: TabName,
    sanity_refresh_interval: int,
) -> None:
    """Initialize startup, refresh, watcher, and artifacts-scope state."""
    self._current_idx = 0
    self._current_attempt_number = None
    # Agents Archive view-foundation (child epic sase-1jm.3.1): startup is
    # always Inbox; the Archive parks and restores through this state.
    from .agents._archive_view import init_agents_archive_view_state

    init_agents_archive_view_state(self)
    # Bypass the ``current_tab`` watcher: setting it via descriptor would
    # try to query widgets that haven't been composed yet. The reactive's
    # internal storage was initialized to "artifacts" by ``App.__init__``;
    # overwrite it here so first paint reflects the requested tab.
    self._reactive_current_tab = initial_tab
    # The Admin Center always opens home-first, but a repeated opener may
    # resume the last section that was successfully active in this or a
    # previous ACE process; a second, non-priority opener meaning inside a
    # working tab jumps to the alternate slot of the same pair. This is
    # one bounded read before the event loop starts; panes and their
    # state remain scoped to one modal lifetime.
    from ..modals.config_center_session import AdminCenterSessionState
    from ..modals.config_center_state import load_admin_center_tab_history
    from ..modals.notification_section_modes import NotificationSectionModes

    self._admin_center_session_state = AdminCenterSessionState()
    self._admin_center_history = load_admin_center_tab_history()
    self._last_admin_center_tab = self._admin_center_history.current
    self._admin_center_tab_durable = self._admin_center_history
    self._admin_center_tab_queued = None
    self._admin_center_tab_save_generation = 0
    self._admin_center_tab_completed_generation = 0
    self._admin_center_tab_save_pending = None
    self._admin_center_tab_save_task = None
    # Notification list section mode choices are per ACE process by design.
    self._notification_section_modes = NotificationSectionModes()
    self._init_proc_observer()
    self.theme = ACE_THEME_NAME
    self._auto_start_axe = auto_start_axe
    self._restart_axe = restart_axe
    self.exit_action = AceExitAction.QUIT
    self._controlled_exit_started = False
    # Set during on_mount to suppress reactive-watcher cold loads that
    # would otherwise duplicate work the mount body already performs.
    self._mounting = False
    # Startup loading flags: flipped to True once the first async load
    # completes. Used to distinguish "not yet loaded" from "loaded, empty"
    # in the TUI's agents and axe surfaces.
    self._patches_first_load_done = False
    self._agents_first_load_done = False
    self._axe_first_load_done = False
    self._axe_services_visited = False
    self._mount_state_loads_done = False
    # Durable one-record-per-session startup telemetry (StartupTelemetryMixin).
    # ``_startup_process_start_mono`` is stamped during ``AceApp.__init__`` and
    # is the historical ``process_start_to_on_mount_seconds`` origin; do not
    # move it. Interpreter/CLI import, app-module import, construct, and
    # compose are recorded separately by ``startup_clock`` as new additive
    # fields so this stamp's meaning stays load-bearing for history.
    self._startup_process_start_mono = time.monotonic()
    self._startup_on_mount_mono = None
    self._startup_first_paint_mono = None
    self._startup_initial_tab = None
    self._startup_agents_ready_mono = None
    self._startup_axe_ready_mono = None
    self._startup_visible_ready_mono = None
    self._startup_telemetry_recorded = False
    self._startup_agents_surface_started = False
    self._startup_agents_baseline_tokens = None
    self._startup_axe_surface_started = False
    self._startup_deferred_loads_released = False
    self._startup_deferred_release_reason = None
    self._startup_deferred_release_mono = None
    self._startup_deferred_fallback_timer = None
    self._startup_host_load1 = None
    self._startup_host_cpu_count = None
    self._startup_patch_relation_index_builds_before_ready = None
    self._startup_auto_refresh_tick_count = 0
    self._startup_auto_refresh_ticks_before_release = None
    self._startup_maintenance_chain_started = False
    self._prompt_bar_import_warm_in_flight = False
    self._prompt_bar_import_warm_done = False
    self._usage_refresh_fallback_started = False
    self._usage_refresh_fallback_first_request_done = False
    self._startup_deferred_post_roster_warmups_pending = False
    self._startup_deferred_post_roster_warmups_source = "unknown"
    self._startup_deferred_monitor_reconcile_pending = False
    self._startup_deferred_monitor_reconcile_source = "unknown"
    self._mount_notification_state_load_started = False
    self._mount_notification_state_load_done = False
    self._mount_deferred_state_load_started = False
    self._mount_deferred_state_load_done = False
    self._feature_flag_cleanup_notice_scheduled = False
    self._feature_flag_cleanup_async_tasks = set()
    self._agents_onboarding_launch_targets_available = False
    self._agents_onboarding_launch_targets_refresh_scheduled = False
    self._agents_onboarding_launch_targets_refresh_running = False
    self._agents_onboarding_launch_targets_refresh_pending = False
    self._agents_onboarding_plugins_installed = True
    self._agents_onboarding_plugins_refresh_scheduled = False
    self._agents_onboarding_plugins_refresh_running = False
    self._agents_onboarding_plugins_refresh_pending = False
    self._update_toast_shown = False
    # Provider names from the last *completed* automatic update result.
    # ``None`` means no completed result has supplied authority yet; an
    # empty tuple is an authoritative completed result with no candidates.
    self._automatic_update_status = None
    self._automatic_update_provider_names = None
    self._automatic_update_check_in_flight = False
    self._automatic_update_check_interval_seconds = (
        _AUTOMATIC_UPDATE_CHECK_INTERVAL_SECONDS
    )
    self._automatic_update_check_timer = None
    self._running_code_state = None
    self._pending_update_restart = None
    self._pending_restart_chain = None
    self._update_attempts_view = None
    self._update_attempts_refresh_in_flight = False
    self._running_code_stale_notified_signature = None
    self._heap_sampler_timer = None
    self._heap_sampler_async_tasks = set()
    self._screenshot_export_previous_sigusr2_handler = None
    self._screenshot_export_signal_loop = None
    self._screenshot_export_request_dir = None
    self._screenshot_export_async_tasks = set()
    # Deferred live-workspace pencil-hint scan coalescing. The expensive
    # per-agent live VCS diff is computed in a background worker after the
    # first agents load applies (never on the startup-critical loader
    # path); these flags collapse refresh bursts into one trailing scan.
    self._live_hints_scan_scheduled = False
    self._live_hints_scan_running = False
    self._live_hints_scan_pending = False
    self._live_hints_scan_source = "unknown"
    self._live_hints_scan_scheduled_signature = None
    self._live_hints_scan_pending_signature = None
    self._live_hints_inflight_signature = None
    self._live_hints_completed_signature = None
    self._live_hints_completed_mono = 0.0
    self._pump_free_async_tasks = set()
    self._auto_refresh_scheduled = False
    self._auto_refresh_running = False
    self._auto_refresh_pending = False
    self._auto_refresh_deferred = False
    self._axe_status_refresh_scheduled = False
    self._axe_status_refresh_running = False
    self._axe_status_refresh_pending = False
    self._axe_targeted_refresh_scheduled = False
    self._axe_targeted_refresh_running = False
    self._axe_targeted_refresh_pending = False
    # Deferred bead-confirmation warmup coalescing. Row/header rendering can
    # only show confirmed bead UI from cache, so the per-candidate bead-store
    # lookup runs in a background worker after an agents load applies; these
    # flags collapse refresh bursts into one trailing scan.
    self._bead_warmup_scan_scheduled = False
    self._bead_warmup_scan_running = False
    self._bead_warmup_scan_pending = False
    self._bead_warmup_scan_source = "unknown"
    self._bead_warmup_scheduled_candidates = None
    self._bead_warmup_forced_projects = set()
    self._bead_warmup_forced_immediate_projects = set()
    self._bead_warmup_index_generation = None
    self._bead_warmup_agent_by_identity = {}
    self._bead_warmup_waiting_agents = {}
    self._bead_warmup_stranded_projects = ()
    self._bead_warmup_waiter_cursor = 0
    self._bead_warmup_stranded_cursor = 0
    self._bead_warmup_stranded_scan_remaining = 0
    self._bead_warmup_stranded_scan_next_at = 0.0
    self._bead_warmup_async_tasks = set()
    # Deferred agent-session plan-preview warmup coalescing. Completion rows
    # read session previews from memory only; plan/bead resolution runs after
    # Agents loads or after a completion menu sees an unresolved session.
    self._agent_session_preview_scan_scheduled = False
    self._agent_session_preview_scan_running = False
    self._agent_session_preview_scan_pending = False
    self._agent_session_preview_scan_source = "unknown"
    self._agent_session_preview_async_tasks = set()
    # Deferred persisted diff-badge classification coalescing. Row
    # rendering can only show the badge from its precomputed field, so the
    # per-row diff/commit reads run in a background worker after an
    # agents load applies; these flags collapse refresh bursts into one
    # trailing scan.
    self._diff_badge_scan_scheduled = False
    self._diff_badge_scan_running = False
    self._diff_badge_scan_pending = False
    self._diff_badge_scan_source = "unknown"
    self._diff_badge_async_tasks = set()
    self._patch_limit_truncated = False
    self.query_string = ensure_limit(query, get_ace_page_size())
    patch_profile = compiled_profile_for_builtin_pane("patches")
    if patch_profile is None:
        raise ValueError("Patch query profile is not registered")
    try:
        remainder, _cap = extract_limit(self.query_string)
    except LimitTokenError:
        remainder = self.query_string
    self.parsed_query = (
        StringMatch("")
        if not remainder.strip()
        else parse_query_for_profile(remainder, patch_profile)
    )
    from ...query import get_sole_project_filter

    # Shared Artifacts scope state is memory-only for this TUI session.
    # Project inventory itself remains lazy and is read off-thread on the
    # first project-backed pane activation.
    self.artifacts_project_scope = get_sole_project_filter(self.parsed_query)
    self._patch_query_scope_seed_attempted = False
    self._patch_query_scope_seed_baseline = None
    self._artifacts_project_choices = None
    self._artifacts_project_choices_loading = False
    self._artifacts_project_picker_pending = False
    self._artifacts_scope_was_picked = False
    self.artifacts_plan_target_bead_id = None
    self.refresh_interval = refresh_interval
    self.sanity_refresh_interval = sanity_refresh_interval
    from ..llm_calls._constants import SLOW_TOOL_CALL_THRESHOLD_MS

    self._slow_tool_call_threshold_ms = SLOW_TOOL_CALL_THRESHOLD_MS
    self._refresh_timer = None
    self._countdown_timer = None
    self._countdown_remaining = refresh_interval

    # Phase 5: navigation gate + inotify watcher for event-driven
    # background refresh.  ``_fs_watcher`` is attached during on_mount
    # post-load and cleared on quit.
    self._nav_gate = NavigationGate()
    self._fs_watcher = None
    self._sdd_beads_dir = None
    self._stall_watchdog = None
    self._stall_watchdog_suspend_signals_wired = False
    from ..util.gc_telemetry import new_app_instance_id

    # One short random ID per app instance (a re-exec is a new instance).
    # Carried on pause, heartbeat, startup, and agent-load records so one
    # busy hour with several restarts stays attributable per instance.
    self._app_instance_id = new_app_instance_id()
    bind_perf = getattr(self, "_bind_perf_instance", None)
    if callable(bind_perf):
        bind_perf()
    self._gc_telemetry = None
    self._gc_policy = None

    # Phase 7 event-driven auto-refresh state.  When the inotify
    # watcher is active, ``_on_artifact_change`` flips the dirty
    # flags; the auto-refresh tick only does work for flags that are
    # set (or when the slow sanity floor below has elapsed). Defaults
    # mark "dirty" so the first tick still primes everything when no
    # watcher event has fired yet.
    self._dirty_patches = True
    self._dirty_agents = True
    self._agents_dirty_generation = 0
    self._dirty_agent_artifact_dirs = ()
    self._dirty_deleted_agent_artifact_dirs = ()
    self._dirty_agent_artifact_generation = 0
    self._dirty_agent_artifact_dir_generations = {}
    self._dirty_deleted_agent_artifact_dir_generations = {}
    self._dirty_agent_artifact_fallback_reason = None
    self._dirty_agent_artifact_fallback_generation = 0
    self._expected_agent_artifact_deletions = {}
    self._expected_agent_artifact_deletions_lock = threading.Lock()
    self._dirty_axe = True
    self._dirty_notifications = True
    self._artifact_change_defer_pending = False
    self._last_full_sanity_refresh = 0.0
    self._last_completed_surface_tokens = {}
    self._agent_artifact_index_change_cursor = None
    self._prompt_editor_suspended = False
    # Phase ``tick-compare-skip``: explicit prompt-active state backing
    # ``_prompt_input_active``. Published by ``PromptInputBar.on_mount`` for
    # every prompt mode and withdrawn by ``_detach_prompt_bar`` /
    # ``on_unmount``. ``None`` while no prompt surface is mounted.
    self._active_prompt_bar = None
    self._prompt_last_mounted_at = None
    self._last_auto_tick_outcome = None
    # Phase ``space-hot-spare``: one idle-mounted inert hidden bar revealed
    # by plain ``<space>``. ``None`` while no spare is mounted.
    self._prompt_bar_spare = None
    self._prompt_bar_spare_timer = None
    self._last_agents_load_mono = 0.0
    # Per-in-flight-agent marker (mtime_ns, size) cache used by the
    # countdown-tick status-transition poll. Each tuple slot is ``None``
    # when that marker was absent on the previous poll so a subsequent
    # file appearance still triggers an exact refresh nudge.
    self._inflight_poll_marker_cache = {}
    self._inflight_poll_scheduled = False
    # Roster-keyed memo of that poll's candidates, so an unchanged roster
    # skips the per-tick roster walk and artifacts-dir resolution.
    self._inflight_poll_candidate_memo = None
    # Visible-list memo for the wrapping terminal-dir stat batch.
    self._terminal_poll_candidate_memo = None
    # ToolRun glance snapshot service (epic sase-1bt phase glance-row-chips).
    # Coalesced worker state for the app-level immutable glance snapshot;
    # the render paths read the snapshot plus ``now`` and never touch disk.
    from sase.ace.tui.tool_runs.snapshot import ToolRunsLoadState

    self._tool_runs_load_state = ToolRunsLoadState()
    self._tool_runs_async_tasks = set()
