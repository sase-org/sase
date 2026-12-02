"""Routing availability and status for the LLM provider registry."""

from __future__ import annotations

from ._registry_maps import (
    model_picker_hidden_provider_names,
    registered_provider_names,
)
from ._registry_routing import (
    ProviderDisableSnapshot,
    ProviderRoutingStatus,
    ProviderTemporarilyDisabledError,
    affected_aliases_by_provider,
    provider_model_counts,
)
from ._registry_state import cached_metadata_payload, provider_cli_available
from .load_balancing import MemberAvailability
from .provider_disable import (
    TemporaryProviderDisable,
    get_active_provider_disables,
    is_provider_id,
)
from .provider_priority import (
    ProviderAvailability,
    ProviderRoutingContext,
    capture_provider_routing_context as priority_capture_context,
    classify_provider_availability,
    classify_provider_availability_many,
    provider_availability_facts,
    resolve_provider_routing_context,
)


def capture_provider_disable_snapshot(
    now: float | None = None,
) -> dict[str, TemporaryProviderDisable]:
    """Capture active provider disables once for one routing operation."""
    return get_active_provider_disables(now)


def capture_provider_routing_context(
    now: float | None = None,
) -> ProviderRoutingContext:
    """Capture active provider disables and priority for one routing operation."""
    return priority_capture_context(now)


def provider_disable_for(
    provider_name: str | None,
    provider_disables: ProviderDisableSnapshot | None = None,
    *,
    routing_context: ProviderRoutingContext | None = None,
) -> TemporaryProviderDisable | None:
    """Return the active disable for *provider_name*, if one is captured."""
    if not provider_name:
        return None
    context = resolve_provider_routing_context(
        provider_disables=provider_disables,
        routing_context=routing_context,
    )
    return context.provider_disables.get(provider_name)


def provider_routing_facts(provider_name: str | None) -> dict[str, object]:
    """Return the provider facts used by pure Rust routing classification."""
    provider = (
        provider_name
        if isinstance(provider_name, str) and is_provider_id(provider_name)
        else "unknown"
    )
    registered = bool(
        provider_name
        and provider == provider_name
        and provider in registered_provider_names()
    )
    hidden = model_picker_hidden_provider_names()
    return provider_availability_facts(
        provider,
        registered=registered,
        user_facing=registered and provider not in hidden,
        cli_available=registered and provider_cli_available(provider),
    )


def provider_routing_availability(
    provider_name: str | None,
    provider_disables: ProviderDisableSnapshot | None = None,
    *,
    routing_context: ProviderRoutingContext | None = None,
) -> ProviderAvailability:
    """Return Rust-derived effective routing availability for *provider_name*."""
    context = resolve_provider_routing_context(
        provider_disables=provider_disables,
        routing_context=routing_context,
    )
    return classify_provider_availability(
        context, provider_routing_facts(provider_name)
    )


def provider_routing_available(
    provider_name: str | None,
    provider_disables: ProviderDisableSnapshot | None = None,
    *,
    routing_context: ProviderRoutingContext | None = None,
) -> bool:
    """Return whether a provider can be used by automatic routing.

    Returns ``False`` only for providers classified as unavailable. Soft
    disables and priority backups remain routable as ``SPARING``.
    """
    return (
        provider_routing_availability(
            provider_name,
            provider_disables,
            routing_context=routing_context,
        ).availability
        != MemberAvailability.UNAVAILABLE
    )


def provider_routing_state(
    provider_name: str | None,
    provider_disables: ProviderDisableSnapshot | None = None,
    *,
    routing_context: ProviderRoutingContext | None = None,
) -> MemberAvailability:
    """Return the Rust-derived tri-state routing availability."""
    return provider_routing_availability(
        provider_name,
        provider_disables,
        routing_context=routing_context,
    ).availability


def build_provider_routing_statuses(
    provider_disables: ProviderDisableSnapshot | None = None,
    *,
    routing_context: ProviderRoutingContext | None = None,
) -> tuple[ProviderRoutingStatus, ...]:
    """Return raw provider routing state for provider-management UI surfaces."""
    context = resolve_provider_routing_context(
        provider_disables=provider_disables,
        routing_context=routing_context,
    )
    disables = context.provider_disables
    payload = cached_metadata_payload()
    providers = payload.get("providers")
    if not isinstance(providers, dict):
        return ()
    hidden = model_picker_hidden_provider_names()
    model_counts = provider_model_counts(payload)
    affected = affected_aliases_by_provider()
    facts = [provider_routing_facts(str(provider)) for provider in sorted(providers)]
    availability = {
        item.provider: item
        for item in classify_provider_availability_many(context, facts)
    }
    rows = [
        ProviderRoutingStatus(
            provider=provider,
            model_count=model_counts.get(provider, 0),
            cli_available=provider_cli_available(provider),
            active_disable=disables.get(provider),
            hidden_from_model_pickers=provider in hidden,
            affected_aliases=affected.get(provider, ()),
            availability=availability[provider].availability,
            provenance=availability[provider].provenance,
            priority=availability[provider].priority,
            eligible_for_priority=availability[provider].eligible_for_priority,
        )
        for provider in sorted(str(name) for name in providers)
    ]
    return tuple(rows)


def raise_if_provider_temporarily_disabled(
    provider_name: str | None,
    provider_disables: ProviderDisableSnapshot | None = None,
    *,
    routing_context: ProviderRoutingContext | None = None,
) -> None:
    """Raise the explicit dispatch diagnostic for a disabled provider."""
    if not provider_name or provider_name not in registered_provider_names():
        return
    disable = provider_disable_for(
        provider_name,
        provider_disables,
        routing_context=routing_context,
    )
    if disable is not None and disable.is_hard:
        raise ProviderTemporarilyDisabledError(provider_name, disable)
