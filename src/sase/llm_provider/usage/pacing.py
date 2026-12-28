"""Read-only inputs to the Rust weekly usage pacing policy."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Any

from sase.config._cache import peek_config_token
from sase.config.core import current_config_token
from sase.core.rust import require_rust_binding
from sase.llm_provider.launch_alias_overrides import active_launch_alias_overrides
from sase.llm_provider.load_balancing import MemberAvailability
from sase.llm_provider.model_alias_policy import BUILTIN_MODEL_ALIAS_NAMES
from sase.llm_provider.model_alias_resolution import provider_for_resolved_target
from sase.llm_provider.model_alias_resolution_resolve import (
    resolve_configured_alias_members,
)
from sase.llm_provider.model_alias_resolution_types import ResolvedModelAlias
from sase.llm_provider.provider_priority import (
    ProviderRoutingContext,
    classify_provider_availability_many,
)
from sase.llm_provider.provider_priority_peek import peek_provider_routing_context
from sase.llm_provider.registry import provider_routing_facts
from sase.llm_provider.temporary_override_peek import peek_active_alias_overrides
from sase.llm_provider.temporary_override_state import TemporaryLLMOverride
from sase.llm_provider.usage.config import (
    UsagePacingSettings,
    get_usage_pacing_settings,
)
from sase.llm_provider.usage.store import load_provider_usage, provider_usage_state_path

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class _PacingInputs:
    snapshot: Mapping[str, Any]
    settings: UsagePacingSettings
    facts: dict[str, dict[str, object]]
    sizes: dict[str, list[dict[str, str | None]]]


# Publish the worker inputs together. Age, resets, provider disables and room
# are evaluated again for every context, even if the file hasn't changed.
_snapshot_cache: tuple[tuple[Any, ...], tuple[Any, ...], _PacingInputs] | None = None


def pacing_display_token(*, poll: bool = False) -> tuple[object, ...] | None:
    """Revalidate warmed pacing on usage writes and as readings age or reset.

    The launch-context tick polls. Completion only sees published tokens.
    """
    cached = _snapshot_cache
    if cached is None or cached[0] != peek_config_token():
        return None
    from .peek import usage_peek_change_token

    return (
        cached[0],
        usage_peek_change_token(cached_only=not poll),
        int(time.time() // 60),
    )


@lru_cache(maxsize=16)
def _warn_once(message: str) -> None:
    log.warning("Ignoring usage pacing, using normal model routing: %s", message)


def _routing_inputs(context: ProviderRoutingContext) -> _PacingInputs | None:
    """Only workers and synchronous callers may access config and usage files."""
    global _snapshot_cache  # noqa: PLW0603

    cached = _snapshot_cache
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        if cached is not None and cached[0] == peek_config_token():
            return cached[2]
        return None

    from sase.llm_provider.config import get_llm_provider_config
    from sase.llm_provider.registry import registered_provider_names

    raw = get_llm_provider_config().get("pacing")
    if raw is None or (isinstance(raw, dict) and raw.get("enabled", False) is False):
        return None
    known = registered_provider_names()
    settings = get_usage_pacing_settings(known)
    if not settings.enabled:
        return None
    token = current_config_token()
    path = provider_usage_state_path()
    file_token: tuple[Any, ...]
    try:
        stat = path.stat()
    except FileNotFoundError:
        file_token = (path, None)
    else:
        file_token = (path, stat.st_ino, stat.st_mtime_ns, stat.st_size)
    if cached is not None and cached[:2] == (token, file_token):
        snapshot = cached[2].snapshot
    else:
        snapshot = load_provider_usage(now=context.captured_at).snapshot
    inputs = _capture_inputs(snapshot, context, known, settings)
    _snapshot_cache = token, file_token, inputs
    return inputs


def routing_usage_pacing(context: ProviderRoutingContext) -> dict[str, Any] | None:
    """Return all decisions together, failing open to the ordinary selectors."""
    try:
        inputs = _routing_inputs(context)
        return _project(inputs, context) if inputs is not None else None
    except Exception as exc:
        _warn_once(str(exc))
        return None


def paced_selector_result(
    context: ProviderRoutingContext,
    size: str,
    trail: tuple[str, ...],
    members: Sequence[ResolvedModelAlias],
    effort: str | None,
) -> ResolvedModelAlias | None:
    """Use the configured pick without consuming a slot in either pool."""
    try:
        projection = context.usage_pacing
        if projection is None:
            return None
        decision = projection["sizes"][size]
        pick = decision["pick"]
        if pick is None:
            return None
        pacing = {**decision, "size": size, "generated_at": context.captured_at}
        if pick["source_size"] == size:
            index = pick["index"]
            return replace(members[index], selector_index=index, pacing=pacing)

        # A borrowed model need not occur in this pool. Keep the requested
        # alias trail and any explicit effort overlay, never an @large override.
        entry = pick["entry"]
        target = f"{entry['provider']}/{entry['model']}"
        effective_effort = effort or entry["effort"]
        index = next(
            (
                i
                for i, member in enumerate(members)
                if member.target == target and member.effort == effective_effort
            ),
            None,
        )
        return ResolvedModelAlias(
            target,
            effective_effort,
            selector_alias=trail[-1],
            alias_trail=trail,
            selector_index=index,
            pacing=pacing,
        )
    except Exception as exc:
        _warn_once(str(exc))
        return None


def _capture_inputs(
    snapshot: Mapping[str, Any],
    context: ProviderRoutingContext,
    known_providers: Sequence[str],
    settings: UsagePacingSettings,
) -> _PacingInputs:
    """Collect written entries in order without ever consulting pool cursors."""
    sizes: dict[str, list[dict[str, str | None]]] = {}
    for size in BUILTIN_MODEL_ALIAS_NAMES:
        members = resolve_configured_alias_members(size, routing_context=context)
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
                }
            )
    facts = {name: provider_routing_facts(name) for name in known_providers}
    return _PacingInputs(snapshot, settings, facts, sizes)


def _project(inputs: _PacingInputs, context: ProviderRoutingContext) -> dict[str, Any]:
    availability = {
        item.provider: item.availability.value
        for item in classify_provider_availability_many(
            context, list(inputs.facts.values())
        )
    }
    sizes = {
        size: [
            {
                **entry,
                "availability": availability.get(
                    entry["provider"] or "", MemberAvailability.UNAVAILABLE.value
                ),
            }
            for entry in entries
        ]
        for size, entries in inputs.sizes.items()
    }
    settings = inputs.settings
    project = require_rust_binding("provider_usage_project_pacing")
    config = {
        "enabled": settings.enabled,
        "prefer": [list(group) for group in settings.prefer],
        "reserve_percent": settings.reserve_percent,
    }
    result: dict[str, Any] = project(
        {
            "snapshot": inputs.snapshot,
            "now": context.captured_at,
            "known_providers": list(inputs.facts),
            "pacing": config,
            "sizes": sizes,
        }
    )
    result["generated_at"] = context.captured_at
    return result


@dataclass(frozen=True)
class UsagePacingInspection:
    """Keep configured membership and live controls alongside the preview.

    Picks and runners-up omit ineligible entries, including exhausted providers.
    """

    preview: dict[str, Any]
    size_providers: dict[str, frozenset[str]]
    context: ProviderRoutingContext
    temporary: Mapping[str, TemporaryLLMOverride]
    launch: Mapping[str, str]


def inspect_usage_pacing(
    snapshot: Mapping[str, Any],
    *,
    known_providers: Sequence[str],
    settings: UsagePacingSettings,
) -> UsagePacingInspection:
    """Project all sizes at one snapshot time and mark live personal choices.

    A provider priority would demote other providers to backups. Remove it
    from the preview context only, keeping actual soft and hard disables.
    """
    now = snapshot["generated_at"]
    context = peek_provider_routing_context(now)
    temporary = peek_active_alias_overrides(now)
    # A hard disable suspends overrides for that provider. Pacing can still
    # act on the underlying pool, just as it does during alias resolution.
    if context.provider_disables:
        temporary = {
            name: override
            for name, override in temporary.items()
            if not (disable := context.provider_disables.get(override.provider))
            or not disable.is_hard
        }
    launch = active_launch_alias_overrides()
    inputs = _capture_inputs(snapshot, context, known_providers, settings)
    result = _project(inputs, replace(context, priority=None))
    result["provider_priority"] = (
        context.priority.provider if context.priority else None
    )
    for size, decision in result["sizes"].items():
        controls = []
        if size in launch:
            controls.append("launch_override")
        if size in temporary:
            controls.append("temporary_override")
        if len(inputs.sizes[size]) == 1:
            controls.append("pin")
        if context.priority:
            controls.append("provider_priority")
        decision["controls"] = controls
    return UsagePacingInspection(
        preview=result,
        size_providers={
            size: frozenset(entry["provider"] for entry in entries if entry["provider"])
            for size, entries in inputs.sizes.items()
        },
        context=context,
        temporary=temporary,
        launch=launch,
    )


def preview_usage_pacing(
    snapshot: Mapping[str, Any],
    *,
    known_providers: Sequence[str],
    settings: UsagePacingSettings,
) -> dict[str, Any]:
    """Return the public preview without the routing context or live overrides."""
    return inspect_usage_pacing(
        snapshot, known_providers=known_providers, settings=settings
    ).preview
