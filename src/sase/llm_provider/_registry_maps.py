"""Metadata map accessors for the LLM provider registry."""

from __future__ import annotations

from typing import Any

from sase.macro.effort import split_model_effort

from ._registry_catalog import hidden_provider_names as catalog_hidden_names
from ._registry_catalog import model_advisory_map as catalog_advisory_map
from ._registry_catalog import (
    provider_interactive_cli_map as catalog_interactive_cli_map,
)
from ._registry_catalog import provider_names as catalog_provider_names
from ._registry_catalog import provider_vendor_map as catalog_vendor_map
from ._registry_catalog import string_map as catalog_string_map
from ._registry_state import cached_metadata_payload, published_metadata_payload


def model_to_provider_map() -> dict[str, str]:
    """Build a ``{model_name → provider_name}`` map from plugin metadata."""
    return catalog_string_map(cached_metadata_payload(), "model_to_provider")


def provider_short_name_map() -> dict[str, str]:
    """Return ``{provider_name → short_label}`` for agent-name suffixes.

    When a plugin doesn't implement ``llm_provider_short_name``, the
    fallback is its entry-point name — preserving today's behavior for
    plugins that haven't been updated.
    """
    return catalog_string_map(cached_metadata_payload(), "provider_short_names")


def model_short_alias_map() -> dict[str, str]:
    """Build a ``{model_name → short_alias}`` map from plugin metadata.

    Each provider plugin may declare an ``llm_model_short_aliases`` hook
    returning a dict of long-form model names to short aliases used in
    multi-model agent name suffixes.  Last writer wins on duplicates.
    """
    return catalog_string_map(cached_metadata_payload(), "model_short_aliases")


def model_advisory_map() -> dict[str, dict[str, str]]:
    """Build a ``{model_name → advisory}`` map from plugin metadata.

    Each advisory is ``{"severity", "label", "detail"}``, already normalized by
    :func:`~sase.llm_provider._registry_metadata.provider_metadata`. Providers
    that declare no ``llm_model_advisories`` hook contribute nothing, so the
    map is empty on a stock install with no advisory-flagged models.
    """
    return catalog_advisory_map(cached_metadata_payload())


def model_advisory_for(model: str | None) -> dict[str, str] | None:
    """Return the advisory for *model*, or ``None`` when it carries none."""
    if not model:
        return None
    return model_advisory_map().get(model)


def provider_supported_reasoning_efforts(
    provider: str | None,
) -> frozenset[str] | None:
    """Return a provider's declared effort capability, or ``None`` if unknown.

    The result comes from the process-cached registry metadata. A missing
    provider or omitted/failed optional hook is unknown rather than empty.
    """
    if not provider:
        return None
    try:
        providers = cached_metadata_payload().get("providers")
        metadata = providers.get(provider) if isinstance(providers, dict) else None
        if not isinstance(metadata, dict):
            return None
        supported = metadata.get("supported_reasoning_efforts")
        if not isinstance(supported, list):
            return None
        return frozenset(str(level) for level in supported)
    except Exception:
        return None


def reasoning_effort_is_honoured(provider: str | None, effort: str | None) -> bool:
    """Whether a provider applies *effort*, defaulting to show when unknown."""
    if not provider or not effort:
        return True
    try:
        supported = provider_supported_reasoning_efforts(provider)
    except Exception:
        return True
    return supported is None or effort in supported


def honoured_reasoning_effort(
    provider: str | None,
    effort: str | None,
    *,
    model: str | None = None,
) -> str | None:
    """Return *effort* when the resolved provider honours it, else ``None``.

    Resolves the capability provider from:
    1. A registered ``provider/`` prefix on *model* (after stripping any
       trailing ``@<effort>`` suffix and skipping ``@alias`` references), so
       OpenCode nested model IDs like ``anthropic/claude-sonnet-4-5`` are not
       misread as provider ``anthropic``.
    2. The explicit non-empty *provider* argument.
    3. ``model_to_provider_map()`` lookup for the stripped non-alias *model*.

    Unknown/legacy providers and registry lookup errors fail open and return
    the normalized effort, matching :func:`reasoning_effort_is_honoured`.
    """
    cleaned_effort = effort.strip() if isinstance(effort, str) else ""
    if not cleaned_effort:
        return None

    cleaned_provider = provider.strip() if isinstance(provider, str) else ""
    cleaned_model = model.strip() if isinstance(model, str) else ""
    base_model: str | None = None
    if cleaned_model and not cleaned_model.startswith("@"):
        base_model, _ = split_model_effort(cleaned_model)

    resolved_provider: str | None = None
    if base_model and "/" in base_model:
        prefix, _ = base_model.split("/", 1)
        if prefix:
            try:
                providers = cached_metadata_payload().get("providers")
            except Exception:
                return cleaned_effort
            if isinstance(providers, dict) and prefix in providers:
                resolved_provider = prefix

    if resolved_provider is None and cleaned_provider:
        resolved_provider = cleaned_provider

    if resolved_provider is None and base_model:
        try:
            resolved_provider = model_to_provider_map().get(base_model)
        except Exception:
            return cleaned_effort

    if reasoning_effort_is_honoured(resolved_provider, cleaned_effort):
        return cleaned_effort
    return None


def provider_cli_status_color_map() -> dict[str, str]:
    """Return provider colors from plugin metadata, plus vendor-family defaults."""
    return catalog_string_map(cached_metadata_payload(), "provider_cli_status_colors")


def provider_cli_status_color_map_memory() -> dict[str, str]:
    """Return published provider colors without loading plugins or reading files.

    Before a successful registry metadata build, callers get an empty mapping
    and can use their deterministic built-in or neutral palette. A later
    successful call to :func:`provider_cli_status_color_map` publishes the
    colors from that same cached payload for memory-only display paths.
    """
    payload = published_metadata_payload()
    if payload is None:
        return {}
    return catalog_string_map(payload, "provider_cli_status_colors")


def provider_interactive_cli_map() -> dict[str, dict[str, Any]]:
    """Return ``{provider_name → interactive CLI descriptor}`` from metadata.

    Each descriptor is the normalized ``llm_interactive_cli`` payload. Providers
    that omit the hook still appear, with ``argv`` defaulting to the
    autodetected CLI name and ``supported`` defaulting to ``True``.
    """
    return catalog_interactive_cli_map(cached_metadata_payload())


def provider_vendor_map() -> dict[str, str]:
    """Return ``{provider_name → vendor}`` from install metadata.

    Providers that omit ``vendor`` appear with an empty string so callers can
    render the secondary menu label without a second payload walk.
    """
    return catalog_vendor_map(cached_metadata_payload())


def model_picker_hidden_provider_names() -> frozenset[str]:
    """Return provider names flagged as hidden from user-facing model pickers.

    Driven by the ``llm_hidden_from_model_pickers`` plugin hook rather than a
    hardcoded provider name, so any provider (built-in or third-party) that
    exists only for testing can opt out of the ACE model picker and ``%model``
    completion catalog while remaining fully registered and routable.
    """
    return catalog_hidden_names(cached_metadata_payload())


def registered_provider_names() -> list[str]:
    """Return all registered LLM provider names (entry-point keys)."""
    return catalog_provider_names(cached_metadata_payload())
