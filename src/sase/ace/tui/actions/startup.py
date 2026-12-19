"""Startup/mount mixin for sase's TUI app.

``StartupMixin`` is the public mixin imported by ``actions.__init__`` and
``AceApp``. Its implementation is split across focused private mixins so this
module stays as a small composition point.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from textual.timer import Timer

from ...query.types import QueryExpr
from ..util.fs_watcher import ArtifactWatcher
from ..util.nav_gate import NavigationGate
from ._startup_common_placeholders import StartupCommonPlaceholdersMixin
from ._startup_feature_flags import StartupFeatureFlagCleanupMixin
from ._startup_history_words import StartupHistoryWordsMixin
from ._startup_loads import StartupLoadsMixin
from ._startup_misspellings import StartupMisspellingsMixin
from ._startup_mount import StartupMountMixin
from ._startup_prompt_catalog import StartupPromptCatalogMixin
from ._startup_prompt_prediction import StartupPromptPredictionMixin
from ._startup_telemetry import StartupTelemetryMixin
from ._startup_watchers import StartupWatchersMixin
from ._state_init import StateInitMixin
from ._usage_refresh_fallback import UsageRefreshFallbackMixin

if TYPE_CHECKING:
    from ..util.gc_policy import GCPolicy
    from ..util.gc_telemetry import GCTelemetry
    from .navigation._types import JumpAllResult
    from ...query_record import QueryRecord
    from ..agent_decks_settings import AgentDecksSettings
    from ..agent_header_settings import AgentHeaderSettings
    from ..current_project_settings import CurrentProjectSettings
    from ..glossary_catalog import PromptGlossaryContext
    from ..models.bead_preview import (
        BeadMentionIndex,
        BeadMentionRequest,
        BeadStoreDirectory,
    )
    from ..prompt_catalog import PromptCatalogSnapshot
    from ..prompt_submission_settings import PromptSubmissionSettings
    from ..repo_mention_catalog import PromptRepoMentionContext
    from ..widgets.prompt_completion import (
        PromptCompletionSettings,
        PromptSpellcheckSettings,
    )
    from ..widgets.macro_arg_assist import MacroAssistEntry
    from sase.macro.glossary_catalog import EditorGlossaryCatalog
    from sase.macro.repo_mention_catalog import EditorRepoMentionCatalog
    from sase.history.prompt_placeholders import (
        CommonPlaceholderIndex,
        CommonPlaceholderSourceToken,
    )
    from sase.history.prompt_misspellings import MisspellingsSourceToken
    from sase.history.prompt_word_index import PromptWordIndex
    from sase.core.prompt_prediction_facade import (
        PromptPredictionCorpus,
        PromptPredictionModel,
    )
    from sase.history.prompt_prediction_archive import ArchivePredictionToken
    from sase.history.prompt_prediction_rows import (
        PromptPredictionProjectResolver,
        PromptPredictionSourceToken,
    )
    from ._startup_history_words import HistoryPromptCacheSourceToken

TabName = Literal["artifacts", "agents", "services"]


class StartupMixin(
    StateInitMixin,
    StartupHistoryWordsMixin,
    StartupPromptPredictionMixin,
    StartupCommonPlaceholdersMixin,
    StartupFeatureFlagCleanupMixin,
    StartupMisspellingsMixin,
    StartupPromptCatalogMixin,
    StartupLoadsMixin,
    UsageRefreshFallbackMixin,
    StartupWatchersMixin,
    StartupMountMixin,
    StartupTelemetryMixin,
):
    """Mixin providing app state initialization and mount-time setup."""

    # Attributes set by ``_init_app_state`` and referenced from other mixins.
    query_string: str
    parsed_query: QueryExpr
    refresh_interval: int
    sanity_refresh_interval: int
    theme: str
    _current_idx: int
    _current_attempt_number: int | None
    _auto_start_axe: bool
    _restart_axe: bool
    _mounting: bool
    _patches_first_load_done: bool
    _agents_first_load_done: bool
    _axe_first_load_done: bool
    _axe_services_visited: bool
    _mount_state_loads_done: bool
    _startup_process_start_mono: float
    _startup_on_mount_mono: float | None
    _startup_first_paint_mono: float | None
    _startup_initial_tab: TabName | None
    _startup_agents_ready_mono: float | None
    _startup_axe_ready_mono: float | None
    _startup_visible_ready_mono: float | None
    _startup_telemetry_recorded: bool
    _startup_agents_surface_started: bool
    _startup_agents_baseline_tokens: object | None
    _startup_axe_surface_started: bool
    _startup_deferred_loads_released: bool
    _startup_deferred_release_reason: str | None
    _startup_deferred_fallback_timer: Timer | None
    _startup_maintenance_chain_started: bool
    _prompt_bar_import_warm_in_flight: bool
    _prompt_bar_import_warm_done: bool
    _usage_refresh_fallback_started: bool
    _usage_refresh_fallback_first_request_done: bool
    _startup_deferred_post_roster_warmups_pending: bool
    _startup_deferred_post_roster_warmups_source: str
    _startup_deferred_monitor_reconcile_pending: bool
    _startup_deferred_monitor_reconcile_source: str
    _mount_notification_state_load_started: bool
    _mount_notification_state_load_done: bool
    _mount_deferred_state_load_started: bool
    _mount_deferred_state_load_done: bool
    _artifacts_pending_provider_target: str | None
    _artifacts_pending_provider_tab: Any
    _artifacts_discovery_teardown: bool
    _artifacts_last_discovery_error: str | None
    _artifacts_last_discovery_mono: float | None
    _feature_flag_cleanup_notice_scheduled: bool
    _agents_onboarding_launch_targets_available: bool
    _agents_onboarding_launch_targets_refresh_scheduled: bool
    _agents_onboarding_launch_targets_refresh_running: bool
    _agents_onboarding_launch_targets_refresh_pending: bool
    _agents_onboarding_plugins_installed: bool
    _agents_onboarding_plugins_refresh_scheduled: bool
    _agents_onboarding_plugins_refresh_running: bool
    _agents_onboarding_plugins_refresh_pending: bool
    _automatic_update_check_in_flight: bool
    _automatic_update_check_interval_seconds: float
    _automatic_update_check_timer: Timer | None
    _running_code_state: Any
    _running_code_stale_notified_signature: Any
    _refresh_timer: Timer | None
    _countdown_timer: Timer | None
    _countdown_remaining: int
    _last_input_mono: float
    _last_input_action: str | None
    _post_mount_background_loads_started: bool
    _project_tag_catalog_startup_warm_scheduled: bool
    _project_tag_warm_refresh_signature: Any
    _jump_all_last_position: JumpAllResult | None
    _nav_gate: NavigationGate
    _fs_watcher: ArtifactWatcher | None
    _stall_watchdog: Any
    _stall_watchdog_suspend_signals_wired: bool
    _app_instance_id: str
    _gc_telemetry: GCTelemetry | None
    _gc_policy: GCPolicy | None
    _w_patch_list: Any
    _w_patch_detail: Any
    _w_relation_panel: Any
    _w_patch_info_panel: Any
    _w_footer: Any
    _w_link_rail: Any
    _w_patch_filter_bar: Any
    _w_agent_detail: Any
    _w_agent_info_panel: Any
    _w_tab_bar: Any
    _saved_queries: dict[str, dict[str, QueryRecord]]
    _dirty_patches: bool
    _dirty_agents: bool
    _dirty_axe: bool
    _dirty_notifications: bool
    _last_full_sanity_refresh: float
    _last_completed_surface_tokens: dict[str, object]
    _link_index: Any
    _link_index_errors: tuple[str, ...]
    _link_index_loading: bool
    _link_index_pending: bool
    _link_index_generation: int
    _user_snippets: dict[str, str]
    _snippets_cache: dict[str, str] | None
    _snippet_match_modes_cache: dict[str, str]
    _pending_snippet_saves: dict[str, str]
    _prompt_catalog: PromptCatalogSnapshot | None
    _prompt_catalog_generation: int
    _prompt_catalog_rebuild_in_flight: bool
    _prompt_catalog_rebuild_pending: bool
    _prompt_catalog_rebuild_pending_force: bool
    _prompt_catalog_rebuild_pending_config_dirty: bool
    _prompt_catalog_projects: set[str | None]
    _prompt_catalog_token_check_last_mono: float
    _prompt_catalog_assist_entries_cache: dict[
        str | None,
        list[MacroAssistEntry],
    ]
    _prompt_glossary_generation: int
    _prompt_glossary_catalogs_by_context: dict[
        PromptGlossaryContext,
        EditorGlossaryCatalog | None,
    ]
    _prompt_glossary_diagnostics_by_context: dict[
        PromptGlossaryContext,
        tuple[str, ...],
    ]
    _prompt_glossary_warming_contexts: set[PromptGlossaryContext]
    _prompt_repo_mention_generation: int
    _prompt_repo_mention_catalogs_by_context: dict[
        PromptRepoMentionContext,
        EditorRepoMentionCatalog | None,
    ]
    _prompt_repo_mention_diagnostics_by_context: dict[
        PromptRepoMentionContext,
        tuple[str, ...],
    ]
    _prompt_repo_mention_warming_contexts: set[PromptRepoMentionContext]
    _bead_store_directory: BeadStoreDirectory | None
    _bead_store_directory_generation: int
    _bead_store_directory_warming: bool
    _bead_mention_index: BeadMentionIndex
    _bead_mention_pending: set[BeadMentionRequest]
    _bead_mention_resolution_in_flight: bool
    _bead_mention_resolution_request_id: int
    _bead_mention_resolution_owner: tuple[int, int] | None
    _prompt_source_watcher: ArtifactWatcher | None
    _prompt_source_watcher_active: bool
    _prompt_source_watched_projects: set[str | None]
    _prompt_source_watch_growth_in_flight: bool
    _prompt_source_watch_growth_pending: bool
    _prompt_source_debounce_timer: Timer | None
    _prompt_source_debounce_config_dirty: bool
    _prompt_completion_settings: PromptCompletionSettings
    _prompt_spellcheck_settings: PromptSpellcheckSettings
    _prompt_submission_settings: PromptSubmissionSettings
    _agent_decks_settings: AgentDecksSettings
    _agent_header_settings: AgentHeaderSettings
    _current_project_settings: CurrentProjectSettings
    _history_prompt_word_index_cache: PromptWordIndex | None
    _history_prompt_word_deletions_cache: frozenset[str] | None
    _history_prompt_words_cache: list[str] | None
    _history_prompt_words_source_token: HistoryPromptCacheSourceToken | None
    _history_prompt_words_rebuild_in_flight: bool
    _history_prompt_words_rebuild_pending: bool
    _prompt_prediction_history_corpus: PromptPredictionCorpus | None
    _prompt_prediction_session_corpus: PromptPredictionCorpus | None
    _prompt_prediction_archive_corpus: PromptPredictionCorpus | None
    _prompt_prediction_archive_token: ArchivePredictionToken | None
    _prompt_prediction_archive_built_at: float
    _prompt_prediction_archive_primed: bool
    _prompt_prediction_model: PromptPredictionModel | None
    _prompt_prediction_source_token: PromptPredictionSourceToken | None
    _prompt_prediction_history_texts: frozenset[str]
    _prompt_prediction_project_resolver: PromptPredictionProjectResolver | None
    _prompt_prediction_session_texts: list[tuple[str, float]]
    _prompt_prediction_session_dirty: bool
    _prompt_prediction_rebuild_in_flight: bool
    _prompt_prediction_rebuild_pending: bool
    _prompt_prediction_disabled: bool
    _prompt_prediction_unavailable: bool
    _prompt_prediction_error_logged: bool
    _common_placeholder_index_cache: CommonPlaceholderIndex | None
    _common_placeholders_cache: list[str] | None
    _common_placeholders_source_token: CommonPlaceholderSourceToken | None
    _common_placeholders_generation: int
    _common_placeholders_rebuild_in_flight: bool
    _common_placeholders_rebuild_pending: bool
    _misspelled_words_cache: frozenset[str] | None
    _allowed_misspellings_cache: frozenset[str] | None
    _misspellings_source_token: MisspellingsSourceToken | None
    _misspellings_generation: int
    _misspellings_rebuild_in_flight: bool
    _misspellings_rebuild_pending: bool
    _slow_tool_call_threshold_ms: int
