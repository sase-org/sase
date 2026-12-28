"""Alias-chain resolution for configured and implicit model aliases."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from sase.macro.effort import split_model_effort

from .load_balancing import (
    ModelAliasSelector,
    ModelAliasSelectorError,
    concatenated_selector_members,
    parse_model_alias_selector,
    pool_availability_mask,
    select_model_alias_selector_index,
)
from .model_alias_policy import (
    BUILTIN_MODEL_ALIAS_NAMES,
    implicit_alias_targets,
    role_alias_fallbacks,
)
from .model_alias_resolution_types import (
    ProviderDisableSnapshot,
    ResolvedModelAlias,
    _ALIAS_RESOLUTION_DEPTH_LIMIT,
    capture_provider_routing_context,
    resolved_target_is_available,
    resolved_target_routing,
    target_is_available,
)
from .types import ModelTier

if TYPE_CHECKING:
    from .provider_disable import TemporaryProviderDisable
    from .provider_priority import ProviderAvailability, ProviderRoutingContext


def _with_suspended_override(
    result: ResolvedModelAlias,
    override: Any,
    disable: TemporaryProviderDisable,
) -> ResolvedModelAlias:
    return replace(
        result,
        suspended_override=override,
        suspended_provider_disable=disable,
    )


def _selector_member_states(
    member_results: Sequence[ResolvedModelAlias],
    routing_context: ProviderRoutingContext,
) -> list[ProviderAvailability]:
    from . import config

    availability_check = config.__dict__.get(
        "_resolved_target_is_available",
        resolved_target_is_available,
    )
    return [
        resolved_target_routing(
            result.target,
            routing_context=routing_context,
            available=target_is_available(
                availability_check,
                result.target,
                routing_context.provider_disables,
                routing_context=routing_context,
            ),
        )
        for result in member_results
    ]


def _pick_selector_member(
    *,
    alias: str,
    selector: ModelAliasSelector,
    member_results: Sequence[ResolvedModelAlias],
    routing_context: ProviderRoutingContext,
    consume: bool,
) -> ResolvedModelAlias | None:
    if any(not result.valid for result in member_results):
        return None
    states = _selector_member_states(member_results, routing_context)
    index = select_model_alias_selector_index(
        alias,
        selector,
        states,
        consume=consume,
    )
    result = replace(member_results[index], selector_index=index)
    if selector.mode != "round_robin":
        return result
    pool_mask = pool_availability_mask(states[: len(selector.members)])
    if any(pool_mask) and index < len(selector.members):
        return replace(result, cursor_alias=alias)
    return result


def _resolve_model_alias_result(
    model: str,
    model_alias_overrides: Mapping[str, str] | None = None,
    *,
    consume: bool = False,
    model_tier: ModelTier = "large",
    provider_disables: ProviderDisableSnapshot | None = None,
    routing_context: ProviderRoutingContext | None = None,
    initial_seen: set[str] | None = None,
    active_selector: str | None = None,
    configured_members: list[ResolvedModelAlias] | None = None,
    temporary_overrides: Mapping[str, Any] | None = None,
) -> ResolvedModelAlias:
    """Internal alias resolver retaining effort and selector provenance."""
    from . import config
    from .launch_alias_overrides import active_launch_alias_overrides

    aliases = config._get_model_aliases()
    configured_only = configured_members is not None
    launch_overrides = (
        {} if configured_only else active_launch_alias_overrides(model_alias_overrides)
    )
    original = model
    # Bound once and shared by recursive member resolutions rather than
    # re-calling the (cheap but cached-lookup-backed) accessors per step.
    role_fallbacks = role_alias_fallbacks()
    role_targets = implicit_alias_targets()
    context = capture_provider_routing_context(
        provider_disables=provider_disables,
        routing_context=routing_context,
    )
    # Loaded lazily and shared by recursive member resolutions.
    overrides: Mapping[str, Any] | None = {} if configured_only else temporary_overrides

    def fail() -> ResolvedModelAlias:
        return ResolvedModelAlias(original, valid=False)

    def resolve(
        value: str,
        *,
        seen: set[str],
        steps: int,
        selector_owner: str | None,
        inherited_effort: str | None,
        trail: tuple[str, ...],
    ) -> ResolvedModelAlias:
        nonlocal overrides
        current = value.strip()
        effort = inherited_effort

        def resolve_selector(
            selector: ModelAliasSelector,
            *,
            owner: str,
            member_trail: tuple[str, ...],
        ) -> ResolvedModelAlias | None:
            member_results = [
                resolve(
                    member,
                    seen=set(seen),
                    steps=steps + 1,
                    selector_owner=owner,
                    inherited_effort=effort,
                    trail=member_trail,
                )
                for member in concatenated_selector_members(selector)
            ]
            if configured_members is not None:
                # The preview consumes all members in written order. Only a
                # scalar target needs the resolver's single return value.
                configured_members.extend(member_results)
                return member_results[0]
            size = next(
                (name for name in member_trail if name in BUILTIN_MODEL_ALIAS_NAMES),
                None,
            )
            if size is not None and not any(
                not member.valid
                or member.applied_override is not None
                or any(name in launch_overrides for name in member.alias_trail)
                for member in member_results
            ):
                from .usage.pacing import paced_selector_result

                paced = paced_selector_result(
                    context, size, member_trail, member_results, effort
                )
                if paced is not None:
                    return paced
            return _pick_selector_member(
                alias=owner,
                selector=selector,
                member_results=member_results,
                routing_context=context,
                consume=consume,
            )

        while steps < _ALIAS_RESOLUTION_DEPTH_LIMIT:
            current, current_effort = split_model_effort(current.strip())
            if effort is None:
                effort = current_effort
            bare = current[1:].strip() if current.startswith("@") else current
            if not bare:
                return fail()

            known_alias = (
                bare in aliases or bare in role_fallbacks or bare in role_targets
            )
            launch_target = launch_overrides.get(bare) if known_alias else None
            if launch_target is not None:
                if bare in seen:
                    return fail()
                seen.add(bare)
                trail = trail + (bare,)
                current = launch_target
                steps += 1
                continue

            # A temporary override suspends selector behavior for that alias,
            # including ``default``.
            if known_alias:
                if overrides is None:
                    overrides = config._active_alias_overrides()
                override = overrides.get(bare)
                if override is not None:
                    override_effort = getattr(override, "effort", None)
                    if not isinstance(override_effort, str):
                        override_effort = None
                    from .registry import provider_disable_for

                    suspended_disable = provider_disable_for(
                        getattr(override, "provider", None),
                        routing_context=context,
                    )
                    if suspended_disable is not None and suspended_disable.is_hard:
                        underlying_target = aliases.get(bare)
                        if underlying_target is None:
                            underlying_target = role_targets.get(bare)
                        if underlying_target is not None:
                            if bare in seen or not underlying_target:
                                return fail()
                            seen.add(bare)
                            next_trail = trail + (bare,)
                            try:
                                selector = parse_model_alias_selector(underlying_target)
                            except ModelAliasSelectorError:
                                return fail()
                            if selector is not None:
                                if selector_owner is not None:
                                    return fail()
                                picked = resolve_selector(
                                    selector, owner=bare, member_trail=next_trail
                                )
                                if picked is None:
                                    return fail()
                                return _with_suspended_override(
                                    picked,
                                    override,
                                    suspended_disable,
                                )
                            result = resolve(
                                underlying_target,
                                seen=set(seen),
                                steps=steps + 1,
                                selector_owner=selector_owner,
                                inherited_effort=effort,
                                trail=next_trail,
                            )
                            return _with_suspended_override(
                                result, override, suspended_disable
                            )
                        fallback = config.implicit_model_alias_fallback_reference(bare)
                        if fallback is not None:
                            if bare in seen:
                                return fail()
                            seen.add(bare)
                            next_trail = trail + (bare,)
                            result = resolve(
                                fallback,
                                seen=set(seen),
                                steps=steps + 1,
                                selector_owner=selector_owner,
                                inherited_effort=effort,
                                trail=next_trail,
                            )
                            return _with_suspended_override(
                                result, override, suspended_disable
                            )
                    return ResolvedModelAlias(
                        f"{override.provider}/{override.model}",
                        effort or override_effort,
                        selector_owner,
                        applied_override=override,
                        alias_trail=trail + (bare,),
                    )

            target: str | None = None
            if bare in aliases:
                target = aliases[bare].strip()
            elif bare in role_targets:
                target = role_targets[bare]

            if target is not None:
                if bare in seen or not target:
                    return fail()
                seen.add(bare)
                trail = trail + (bare,)
                try:
                    selector = parse_model_alias_selector(target)
                except ModelAliasSelectorError:
                    return fail()
                if selector is not None:
                    # A selector reached from a member of another selector is
                    # invalid, matching cycle/depth fail-closed behavior.
                    if selector_owner is not None:
                        return fail()
                    picked = resolve_selector(selector, owner=bare, member_trail=trail)
                    if picked is None:
                        return fail()
                    return picked
                current = target
                steps += 1
                continue

            fallback_reference = config.implicit_model_alias_fallback_reference(bare)
            if fallback_reference is not None:
                if bare in seen:
                    return fail()
                seen.add(bare)
                trail = trail + (bare,)
                current = fallback_reference
                steps += 1
                continue

            # A concrete model name (or dangling alias reference) is terminal.
            return ResolvedModelAlias(
                bare if current.startswith("@") else current,
                effort,
                selector_owner,
                alias_trail=trail,
            )
        return fail()

    return resolve(
        model,
        seen=set() if initial_seen is None else set(initial_seen),
        steps=0,
        selector_owner=active_selector,
        inherited_effort=None,
        trail=(),
    )


def resolve_configured_alias_members(
    alias: str, *, routing_context: ProviderRoutingContext
) -> tuple[ResolvedModelAlias, ...]:
    """Follow configured aliases without applying overrides or selecting a pool."""
    members: list[ResolvedModelAlias] = []
    scalar = _resolve_model_alias_result(
        f"@{alias}",
        routing_context=routing_context,
        configured_members=members,
    )
    return tuple(members) if members else (scalar,)


def resolve_model_alias_with_effort(
    model: str,
    model_alias_overrides: Mapping[str, str] | None = None,
    *,
    consume: bool = False,
    model_tier: ModelTier = "large",
    provider_disables: ProviderDisableSnapshot | None = None,
    routing_context: ProviderRoutingContext | None = None,
    initial_seen: set[str] | None = None,
    active_selector: str | None = None,
    temporary_overrides: Mapping[str, Any] | None = None,
) -> ResolvedModelAlias:
    """Resolve *model*, retaining alias-borne effort and selector provenance.

    ``consume=False`` is the safe default for display, completion, doctor, and
    preview callers. Authoritative launch lanes pass ``consume=True`` so each
    launched agent advances a round-robin cursor exactly once.

    ``initial_seen`` and ``active_selector`` are used when resolving a selector
    member so nested selectors and cycles fail closed.
    """
    return _resolve_model_alias_result(
        model,
        model_alias_overrides,
        consume=consume,
        model_tier=model_tier,
        provider_disables=provider_disables,
        routing_context=routing_context,
        initial_seen=initial_seen,
        active_selector=active_selector,
        temporary_overrides=temporary_overrides,
    )


def resolve_model_alias(
    model: str,
    model_alias_overrides: Mapping[str, str] | None = None,
    *,
    consume: bool = False,
    model_tier: ModelTier = "large",
    provider_disables: ProviderDisableSnapshot | None = None,
    routing_context: ProviderRoutingContext | None = None,
) -> str:
    """Resolve a model alias to its concrete target string.

    Alias values may be round-robin pools, ordered fallback chains, or a
    parenthesized pool with a last-resort tail. Launch overrides win first,
    followed by temporary overrides, configured aliases, and implicit role
    fallbacks. Invalid chains fail closed to the input.
    """
    return resolve_model_alias_with_effort(
        model,
        model_alias_overrides,
        consume=consume,
        model_tier=model_tier,
        provider_disables=provider_disables,
        routing_context=routing_context,
    ).target
