"""Read-only inputs to the Rust weekly usage pacing policy."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from sase.core.rust import require_rust_binding
from sase.llm_provider.launch_alias_overrides import active_launch_alias_overrides
from sase.llm_provider.load_balancing import MemberAvailability
from sase.llm_provider.model_alias_policy import BUILTIN_MODEL_ALIAS_NAMES
from sase.llm_provider.model_alias_resolution import provider_for_resolved_target
from sase.llm_provider.model_alias_resolution_resolve import (
    resolve_configured_alias_members,
)
from sase.llm_provider.provider_priority import (
    ProviderRoutingContext,
    classify_provider_availability_many,
)
from sase.llm_provider.provider_priority_peek import peek_provider_routing_context
from sase.llm_provider.registry import provider_routing_facts
from sase.llm_provider.temporary_override_peek import peek_active_alias_overrides
from sase.llm_provider.usage.config import UsagePacingSettings


def _configured_entries(
    context: ProviderRoutingContext, known_providers: Sequence[str]
) -> tuple[dict[str, list[dict[str, str | None]]], set[str]]:
    """Collect written entries in order without ever consulting pool cursors."""
    availability = {
        item.provider: item.availability.value
        for item in classify_provider_availability_many(
            context, [provider_routing_facts(name) for name in known_providers]
        )
    }
    sizes: dict[str, list[dict[str, str | None]]] = {}
    pins: set[str] = set()
    for size in BUILTIN_MODEL_ALIAS_NAMES:
        members = resolve_configured_alias_members(size, routing_context=context)
        if len(members) == 1:
            pins.add(size)
        sizes[size] = []
        for resolved in members:
            provider = provider_for_resolved_target(resolved.target)
            if not resolved.valid or not provider:
                raise ValueError(f"Cannot resolve @{size} member {resolved.target!r}")
            sizes[size].append(
                {
                    "provider": provider,
                    "model": resolved.target.removeprefix(f"{provider}/"),
                    "effort": resolved.effort,
                    "availability": availability.get(
                        provider, MemberAvailability.UNAVAILABLE.value
                    ),
                }
            )
    return sizes, pins


def preview_usage_pacing(
    snapshot: Mapping[str, Any],
    *,
    known_providers: Sequence[str],
    settings: UsagePacingSettings,
) -> dict[str, Any]:
    """Project all sizes at one snapshot time and mark live personal choices.

    A provider priority would demote other providers to backups. Remove it
    from the preview context only, keeping actual soft and hard disables.
    """
    now = snapshot["generated_at"]
    context = peek_provider_routing_context(now)
    temporary = peek_active_alias_overrides(now)
    launch = active_launch_alias_overrides()
    sizes, pins = _configured_entries(replace(context, priority=None), known_providers)
    project = require_rust_binding("provider_usage_project_pacing")
    config = {
        "prefer": [list(group) for group in settings.prefer],
        "reserve_percent": settings.reserve_percent,
    }
    result: dict[str, Any] = project(
        {
            "snapshot": snapshot,
            "now": now,
            "known_providers": list(known_providers),
            "pacing": config,
            "sizes": sizes,
        }
    )
    result["config"] = config
    result["generated_at"] = now
    result["provider_priority"] = (
        context.priority.provider if context.priority else None
    )
    for size, decision in result["sizes"].items():
        controls = []
        if size in launch:
            controls.append("launch_override")
        if size in temporary:
            controls.append("temporary_override")
        if size in pins:
            controls.append("pin")
        if context.priority:
            controls.append("provider_priority")
        decision["controls"] = controls
    return result
