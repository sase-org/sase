"""Provider instantiation and model resolution for the LLM registry."""

from __future__ import annotations

import os
from collections.abc import Mapping

from ._registry_availability import (
    provider_disable_for,
    provider_routing_state,
    raise_if_provider_temporarily_disabled,
)
from ._registry_maps import model_to_provider_map, registered_provider_names
from ._registry_plugins import create_provider
from ._registry_routing import ProviderDisableSnapshot
from ._registry_state import LLM_EXEC_PROVIDER_ENV, cached_metadata_payload
from .base import LLMProvider
from .config import get_llm_provider_config, resolve_model_alias_with_effort
from .load_balancing import MemberAvailability
from .provider_priority import ProviderRoutingContext, resolve_provider_routing_context
from .types import ModelTier


def get_provider(
    name: str | None = None,
    *,
    provider_disables: ProviderDisableSnapshot | None = None,
    routing_context: ProviderRoutingContext | None = None,
) -> LLMProvider:
    """Get an instantiated LLM provider by name.

    Args:
        name: Provider name. If None, uses the default from config.

    Returns:
        An :class:`LLMPluginManager` wrapping the requested plugin.

    Raises:
        KeyError: If the provider name is not registered as an entry point.
    """
    if name is None:
        name = get_default_provider_name(
            provider_disables=provider_disables,
            routing_context=routing_context,
        )
    raise_if_provider_temporarily_disabled(
        name,
        provider_disables,
        routing_context=routing_context,
    )
    return create_provider(name)


def resolve_execution_provider_name(
    requested_provider: str | None = None,
    *,
    provider_disables: ProviderDisableSnapshot | None = None,
    routing_context: ProviderRoutingContext | None = None,
) -> str:
    """Return the provider that should execute an invocation.

    ``SASE_LLM_EXEC_PROVIDER`` deliberately changes only runtime dispatch. The
    requested provider and model remain the source of display and chat metadata.
    Registration is validated later by :func:`get_provider`, at the same lookup
    choke point used for ordinary invocations.
    """
    requested = requested_provider or get_default_provider_name(
        provider_disables=provider_disables,
        routing_context=routing_context,
    )
    override = os.environ.get(LLM_EXEC_PROVIDER_ENV, "").strip()
    return override or requested


def resolve_model_provider(
    model_override: str,
    model_alias_overrides: Mapping[str, str] | None = None,
    *,
    consume: bool = False,
    model_tier: ModelTier = "large",
    provider_disables: ProviderDisableSnapshot | None = None,
    routing_context: ProviderRoutingContext | None = None,
) -> tuple[str | None, str]:
    """Resolve a model override string to (provider_name, model_name).

    Supports three resolution strategies:

    1. Configured aliases: ``"other"`` → ``"claude/opus"``
    2. Explicit provider syntax: ``"codex/o3"`` → ``("codex", "o3")``
    3. Implicit via plugin metadata: ``"o3"`` → ``("codex", "o3")``

    If neither matches, returns ``(None, model_override)`` so the caller
    falls back to the default provider.

    Args:
        model_override: The raw model override string from ``%model`` directive.

    Returns:
        Tuple of (provider_name_or_none, clean_model_name).
    """
    provider, model, _ = resolve_model_provider_with_effort(
        model_override,
        model_alias_overrides,
        consume=consume,
        model_tier=model_tier,
        provider_disables=provider_disables,
        routing_context=routing_context,
    )
    return provider, model


def resolve_model_provider_with_effort(
    model_override: str,
    model_alias_overrides: Mapping[str, str] | None = None,
    *,
    consume: bool = False,
    model_tier: ModelTier = "large",
    provider_disables: ProviderDisableSnapshot | None = None,
    routing_context: ProviderRoutingContext | None = None,
) -> tuple[str | None, str, str | None]:
    """Resolve a model override to provider/model plus alias-borne effort.

    Selector-backed targets retain their explicit provider prefix even when
    that provider is not registered. That lets authoritative launches fail at
    the normal provider lookup with an actionable diagnostic when every pool or
    fallback member is unavailable, instead of silently rerouting the model to
    the default provider.
    """
    provider, model, effort, _alias_trail = _resolve_model_provider_with_trail(
        model_override,
        model_alias_overrides,
        consume=consume,
        model_tier=model_tier,
        provider_disables=provider_disables,
        routing_context=routing_context,
    )
    return provider, model, effort


def _resolve_model_provider_with_trail(
    model_override: str,
    model_alias_overrides: Mapping[str, str] | None = None,
    *,
    consume: bool = False,
    model_tier: ModelTier = "large",
    provider_disables: ProviderDisableSnapshot | None = None,
    routing_context: ProviderRoutingContext | None = None,
) -> tuple[str | None, str, str | None, tuple[str, ...]]:
    """Resolve a model override to provider/model/effort plus alias hops."""
    provider, model, effort, alias_trail, _cursor_alias = (
        resolve_model_provider_with_cursor(
            model_override,
            model_alias_overrides,
            consume=consume,
            model_tier=model_tier,
            provider_disables=provider_disables,
            routing_context=routing_context,
        )
    )
    return provider, model, effort, alias_trail


def resolve_model_provider_with_cursor(
    model_override: str,
    model_alias_overrides: Mapping[str, str] | None = None,
    *,
    consume: bool = False,
    model_tier: ModelTier = "large",
    provider_disables: ProviderDisableSnapshot | None = None,
    routing_context: ProviderRoutingContext | None = None,
) -> tuple[str | None, str, str | None, tuple[str, ...], str | None]:
    """Resolve a model override plus the load-balanced cursor owner, if any."""
    resolved = resolve_model_alias_with_effort(
        model_override,
        model_alias_overrides,
        consume=consume,
        model_tier=model_tier,
        provider_disables=provider_disables,
        routing_context=routing_context,
    )
    model_override = resolved.target

    # 1. Check for explicit provider/model syntax
    if "/" in model_override:
        prefix, rest = model_override.split("/", 1)
        if prefix in registered_provider_names() or resolved.selector_alias is not None:
            return (
                prefix,
                rest,
                resolved.effort,
                resolved.alias_trail,
                resolved.cursor_alias,
            )

    # 2. Check the plugin-supplied model-to-provider map
    provider = model_to_provider_map().get(model_override)
    if provider:
        return (
            provider,
            model_override,
            resolved.effort,
            resolved.alias_trail,
            resolved.cursor_alias,
        )

    # 3. Unknown model — fall back to default provider
    return (
        None,
        model_override,
        resolved.effort,
        resolved.alias_trail,
        (resolved.cursor_alias),
    )


def get_configured_default_provider_name(
    *,
    provider_disables: ProviderDisableSnapshot | None = None,
    routing_context: ProviderRoutingContext | None = None,
) -> str:
    """Get the configured/autodetected provider without temporary overrides.

    Autodetect candidates are walked twice: the first pass accepts only
    ``PREFERRED`` candidates, and only when nothing matches does a second
    pass accept ``SPARING`` (soft-disabled) candidates too. This keeps a
    soft-disabled provider deprioritized without ever excluding it outright.
    """
    config = get_llm_provider_config()
    provider = config.get("provider")
    if isinstance(provider, str) and provider:
        return provider

    context = resolve_provider_routing_context(
        provider_disables=provider_disables,
        routing_context=routing_context,
    )
    candidates = cached_metadata_payload().get("autodetect_candidates")
    if not isinstance(candidates, list):
        candidates = []
    names = [str(item.get("provider")) for item in candidates if isinstance(item, dict)]
    for accepted in (
        (MemberAvailability.PREFERRED,),
        (MemberAvailability.PREFERRED, MemberAvailability.SPARING),
    ):
        for name in names:
            if provider_routing_state(name, routing_context=context) in accepted:
                return name

    raise RuntimeError(
        "No LLM provider is available. Install a provider plugin "
        "or set llm_provider.provider explicitly."
    )


def get_default_provider_name(
    *,
    provider_disables: ProviderDisableSnapshot | None = None,
    routing_context: ProviderRoutingContext | None = None,
) -> str:
    """Get the effective default provider name.

    An active temporary LLM override (see
    :mod:`sase.llm_provider.temporary_override`) wins over both the
    configured default and autodetect — it represents an explicit, recent
    user choice.  A hard disable on the override's provider suspends it (see
    :func:`get_configured_default_provider_name`); a soft disable does not —
    the override stays the active default.  When no override is active,
    falls back to the configured default if set; otherwise walks registered
    plugins in ``llm_autodetect_priority`` order (ascending) and picks the
    first whose ``llm_autodetect_cli_name`` is on ``PATH``.  A plugin
    returning ``None`` from ``llm_autodetect_cli_name`` is always eligible,
    which is intended for non-CLI providers; built-in CLI providers declare a
    CLI name.

    Raises:
        RuntimeError: If no plugin declares an autodetect priority.
    """
    # Lazy import to avoid an import cycle: temporary_override imports
    # from this module's siblings via __init__.py.
    from .temporary_override import get_active_temporary_override

    context = resolve_provider_routing_context(
        provider_disables=provider_disables,
        routing_context=routing_context,
    )
    override = get_active_temporary_override()
    if override is not None:
        disable = provider_disable_for(override.provider, routing_context=context)
        if disable is None or not disable.is_hard:
            return override.provider

    return get_configured_default_provider_name(routing_context=context)
