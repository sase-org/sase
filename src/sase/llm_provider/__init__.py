"""LLM Provider abstraction layer.

Provides a pluggable interface for LLM backends (Claude, Antigravity, etc.)
with shared preprocessing, postprocessing, and orchestration.
"""

from typing import TYPE_CHECKING

from sase._lazy_exports import lazy_dir, lazy_getattr

from ._subprocess import stream_process_output
from .alias_view import (
    AliasKind,
    AliasView,
    BUILTIN_MODEL_ALIAS_BUCKET_NAMES,
    BucketView,
    ModelsPanelOwnership,
    ModelsPanelRow,
    ModelsPanelSection,
    build_alias_views,
    build_models_panel_rows,
    is_user_owned,
    split_bucket_members,
    split_models_panel_rows,
)
from .base import LLMProvider
from .config import (
    DEFAULT_MODEL_ALIAS_HISTORY_LIMIT,
    EffectiveDefaultEffortSnapshot,
    ModelAliasConfigSource,
    default_reasoning_effort,
    effective_default_effort_snapshot,
    get_builtin_model_aliases,
    get_custom_model_aliases,
    get_model_alias_history_limit,
    model_alias_bucket,
    model_alias_bucket_description,
    model_alias_bucket_names,
    model_alias_config_source,
    model_alias_description,
)
from .effort_override import (
    EffortOverrideStateError,
    TemporaryEffortOverride,
    clear_effort_override,
    get_active_effort_override,
    set_effort_override,
    set_effort_override_until,
)
from .messages import AIMessage, BaseMessage, HumanMessage, MessageContent
from .postprocessing import log_prompt_and_response, save_prompt_to_file
from .provider_disable import (
    ProviderDisableStateError,
    TemporaryProviderDisable,
    disable_provider,
    disable_provider_until,
    enable_provider,
    get_active_provider_disable,
    get_active_provider_disables,
)
from .provider_disable_peek import peek_active_provider_disables
from .provider_priority import (
    ProviderAvailability,
    ProviderPriorityDecode,
    ProviderPriorityStateError,
    ProviderPriorityWriteStatus,
    ProviderPriorityWriteOutcome,
    ProviderRoutingContext,
    TemporaryProviderPriority,
    capture_provider_routing_context,
    classify_provider_availability,
    clear_provider_priority,
    get_active_provider_priority,
    provider_priority_route_key,
    provider_priority_state_path,
    provider_routing_context_from_parts,
    provider_routing_context_route_key,
    set_provider_priority,
    set_provider_priority_until,
)
from .provider_priority_peek import (
    peek_active_provider_priority,
    peek_provider_priority_change_token,
    peek_provider_priority_decode,
    peek_provider_routing_context,
)
from .registry import (
    ProviderRoutingStatus,
    ProviderTemporarilyDisabledError,
    build_provider_routing_statuses,
    capture_provider_disable_snapshot,
    format_provider_disable_expiry,
    get_provider,
    provider_routing_available,
    raise_if_provider_temporarily_disabled,
)
from .retry_config import (
    ProviderRetryConfig,
    RetryState,
    get_retry_config,
    get_wait_time,
    is_retryable_error,
)
from .temporary_override import (
    TemporaryLLMOverride,
    clear_alias_override,
    clear_temporary_override,
    get_active_alias_override,
    get_active_alias_overrides,
    get_active_temporary_override,
    parse_override_duration,
    peek_active_alias_overrides,
    resolve_effective_default_provider_model,
    set_alias_override,
    set_alias_override_until,
    set_temporary_override,
)
from .types import LLMInvocationError, LoggingContext, ModelTier
from .usage import (
    ProviderUsageAccountContext,
    ProviderUsageRefreshReservation,
    ProviderUsageRefreshReservationOutcome,
    ProviderUsageStateError,
    ProviderUsageStoreDiagnostic,
    ProviderUsageStoreRead,
    ProviderUsageStoreWriteOutcome,
    load_provider_usage,
    prepare_provider_usage_account_context,
    provider_usage_state_path,
    record_provider_usage_observation,
    release_provider_usage_refresh,
    reserve_provider_usage_refresh,
)

__all__ = [
    "AIMessage",
    "AliasKind",
    "AliasView",
    "BUILTIN_MODEL_ALIAS_BUCKET_NAMES",
    "BucketView",
    "BaseMessage",
    "FileRefMode",
    "DEFAULT_MODEL_ALIAS_HISTORY_LIMIT",
    "EffectiveDefaultEffortSnapshot",
    "EffortOverrideStateError",
    "HumanMessage",
    "LLMInvocationError",
    "LLMProvider",
    "LoggingContext",
    "MessageContent",
    "ModelTier",
    "ModelAliasConfigSource",
    "ModelsPanelOwnership",
    "ModelsPanelRow",
    "ModelsPanelSection",
    "PreprocessResult",
    "ProviderRetryConfig",
    "ProviderUsageAccountContext",
    "ProviderUsageRefreshReservation",
    "ProviderUsageRefreshReservationOutcome",
    "ProviderUsageStateError",
    "ProviderUsageStoreDiagnostic",
    "ProviderUsageStoreRead",
    "ProviderUsageStoreWriteOutcome",
    "ProviderDisableStateError",
    "ProviderAvailability",
    "ProviderPriorityDecode",
    "ProviderPriorityStateError",
    "ProviderPriorityWriteStatus",
    "ProviderPriorityWriteOutcome",
    "ProviderRoutingStatus",
    "ProviderRoutingContext",
    "ProviderTemporarilyDisabledError",
    "RetryState",
    "TemporaryLLMOverride",
    "TemporaryEffortOverride",
    "TemporaryProviderDisable",
    "TemporaryProviderPriority",
    "build_alias_views",
    "build_models_panel_rows",
    "build_provider_routing_statuses",
    "capture_provider_disable_snapshot",
    "capture_provider_routing_context",
    "clear_alias_override",
    "clear_effort_override",
    "clear_temporary_override",
    "clear_provider_priority",
    "classify_provider_availability",
    "default_reasoning_effort",
    "disable_provider",
    "disable_provider_until",
    "enable_provider",
    "effective_default_effort_snapshot",
    "get_active_alias_override",
    "get_active_alias_overrides",
    "get_active_effort_override",
    "get_active_provider_disable",
    "get_active_provider_disables",
    "get_active_provider_priority",
    "get_active_temporary_override",
    "get_builtin_model_aliases",
    "get_custom_model_aliases",
    "get_model_alias_history_limit",
    "get_provider",
    "get_retry_config",
    "get_wait_time",
    "invoke_agent",
    "is_user_owned",
    "is_retryable_error",
    "log_prompt_and_response",
    "load_provider_usage",
    "model_alias_config_source",
    "model_alias_bucket",
    "model_alias_bucket_description",
    "model_alias_bucket_names",
    "model_alias_description",
    "parse_override_duration",
    "peek_active_alias_overrides",
    "peek_active_provider_disables",
    "peek_active_provider_priority",
    "peek_provider_priority_change_token",
    "peek_provider_priority_decode",
    "peek_provider_routing_context",
    "provider_priority_route_key",
    "provider_priority_state_path",
    "provider_routing_context_from_parts",
    "provider_routing_context_route_key",
    "provider_routing_available",
    "provider_usage_state_path",
    "preprocess_prompt",
    "preprocess_prompt_early",
    "preprocess_prompt_late",
    "resolve_effective_default_provider_model",
    "format_provider_disable_expiry",
    "raise_if_provider_temporarily_disabled",
    "save_prompt_to_file",
    "set_alias_override",
    "set_alias_override_until",
    "set_effort_override",
    "set_effort_override_until",
    "set_temporary_override",
    "set_provider_priority",
    "set_provider_priority_until",
    "prepare_provider_usage_account_context",
    "record_provider_usage_observation",
    "release_provider_usage_refresh",
    "reserve_provider_usage_refresh",
    "split_bucket_members",
    "split_models_panel_rows",
    "stream_process_output",
]

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "FileRefMode": ("sase.llm_provider.preprocessing", "FileRefMode"),
    "PreprocessResult": ("sase.llm_provider.preprocessing", "PreprocessResult"),
    "invoke_agent": ("sase.llm_provider._invoke", "invoke_agent"),
    "preprocess_prompt": ("sase.llm_provider.preprocessing", "preprocess_prompt"),
    "preprocess_prompt_early": (
        "sase.llm_provider.preprocessing",
        "preprocess_prompt_early",
    ),
    "preprocess_prompt_late": (
        "sase.llm_provider.preprocessing",
        "preprocess_prompt_late",
    ),
}

if TYPE_CHECKING:
    from ._invoke import invoke_agent
    from .preprocessing import (
        FileRefMode,
        PreprocessResult,
        preprocess_prompt,
        preprocess_prompt_early,
        preprocess_prompt_late,
    )


def __getattr__(name: str) -> object:
    """Resolve re-exports whose import chains are too large for TUI startup."""
    return lazy_getattr(__name__, globals(), _LAZY_EXPORTS, name)


def __dir__() -> list[str]:
    return lazy_dir(globals(), _LAZY_EXPORTS)


# PEP 562 entry points are called by Python, not by normal in-file code.
_PEP562_HOOKS = (__getattr__, __dir__)
_PACKAGE_GETATTR = __getattr__
_PACKAGE_DIR = __dir__
