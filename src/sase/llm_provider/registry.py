"""Provider registry for LLM backends.

Providers are discovered by :mod:`sase.llm_provider._registry_plugins` via
``importlib.metadata.entry_points(group="sase_llm")``. Metadata normalization
and cache fingerprints live in :mod:`sase.llm_provider._registry_metadata`,
while catalog assembly lives in :mod:`sase.llm_provider._registry_catalog`.
This module remains the stable façade for registry access and model resolution;
routing state and diagnostics live in :mod:`sase.llm_provider._registry_routing`.

The façade re-exports the public surface implemented by the split modules
:mod:`sase.llm_provider._registry_state`,
:mod:`sase.llm_provider._registry_maps`,
:mod:`sase.llm_provider._registry_availability`, and
:mod:`sase.llm_provider._registry_resolution`.

Dispatch uses a single-plugin :class:`pluggy.PluginManager` so only the
selected provider's ``llm_invoke`` hook fires.  Metadata lookups (known
model names, skill deploy paths, auto-detection, retry defaults, ...)
share a memoized multi-plugin PM built by
:func:`sase.llm_provider._registry_state.cached_plugin_manager`, and
callers iterate ``pm.list_name_plugin()`` to collect per-plugin values.
"""

from ._registry_availability import (
    build_provider_routing_statuses,
    capture_provider_disable_snapshot,
    capture_provider_routing_context,
    provider_disable_for,
    provider_routing_availability,
    provider_routing_available,
    provider_routing_facts,
    raise_if_provider_temporarily_disabled,
)
from ._registry_catalog import model_advisory_color, model_advisory_marker
from ._registry_maps import (
    honoured_reasoning_effort,
    model_advisory_for,
    model_advisory_map,
    model_picker_hidden_provider_names,
    model_short_alias_map,
    model_to_provider_map,
    provider_cli_status_color_map,
    provider_cli_status_color_map_memory,
    provider_interactive_cli_map,
    provider_short_name_map,
    provider_supported_reasoning_efforts,
    provider_vendor_map,
    reasoning_effort_is_honoured,
    registered_provider_names,
)
from ._registry_metadata import provider_path_env_var
from ._registry_resolution import (
    get_configured_default_provider_name,
    get_default_provider_name,
    get_provider,
    resolve_execution_provider_name,
    resolve_model_provider,
    resolve_model_provider_with_cursor,
    resolve_model_provider_with_effort,
    split_resolved_model_provider,
)
from ._registry_routing import (
    ProviderRoutingStatus,
    ProviderTemporarilyDisabledError,
    format_provider_disable_expiry,
    format_provider_model_label,
)
from ._registry_state import (
    LLM_EXEC_PROVIDER_ENV,
    get_llm_metadata_payload,
    iter_plugins,
)

__all__ = [
    "LLM_EXEC_PROVIDER_ENV",
    "ProviderRoutingStatus",
    "ProviderTemporarilyDisabledError",
    "build_provider_routing_statuses",
    "capture_provider_disable_snapshot",
    "capture_provider_routing_context",
    "format_provider_disable_expiry",
    "format_provider_model_label",
    "get_configured_default_provider_name",
    "get_default_provider_name",
    "get_llm_metadata_payload",
    "get_provider",
    "honoured_reasoning_effort",
    "iter_plugins",
    "model_advisory_color",
    "model_advisory_for",
    "model_advisory_map",
    "model_advisory_marker",
    "model_picker_hidden_provider_names",
    "model_short_alias_map",
    "model_to_provider_map",
    "provider_cli_status_color_map",
    "provider_cli_status_color_map_memory",
    "provider_disable_for",
    "provider_interactive_cli_map",
    "provider_path_env_var",
    "provider_routing_availability",
    "provider_routing_available",
    "provider_routing_facts",
    "provider_short_name_map",
    "provider_supported_reasoning_efforts",
    "provider_vendor_map",
    "raise_if_provider_temporarily_disabled",
    "reasoning_effort_is_honoured",
    "registered_provider_names",
    "resolve_execution_provider_name",
    "resolve_model_provider",
    "resolve_model_provider_with_cursor",
    "resolve_model_provider_with_effort",
    "split_resolved_model_provider",
]
