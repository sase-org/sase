"""Canonical values and display labels for the custom approval modal."""

from sase.core.runner_slots.urgency import UrgencyLevelView
from sase.macro.queue_directive import (
    QueueCapacity,
    QueueCapacityMultiplier,
    validate_queue_capacity_or_multiplier,
)
from sase.wait_spec import WaitSpecError, format_wait_spec, parse_wait_spec

from .approval_weight import (
    ROLE_LINE_SOURCE,
    URGENCY_SOURCE,
    WeightPreview,
    display_weight,
)
from .plan_approval_results import PlanApprovalChoice


def canonical_wait_spec(wait_spec: str | None) -> str | None:
    """Return the canonical display/submission form for a wait spec."""
    text = wait_spec.strip() if isinstance(wait_spec, str) else ""
    if not text:
        return None
    return format_wait_spec(parse_wait_spec(text))


def canonical_capacity(capacity: QueueCapacity | str | None) -> QueueCapacity | None:
    """Return a validated capacity budget, or ``None`` for omission."""
    if capacity is None:
        return None
    return validate_queue_capacity_or_multiplier(capacity)


def format_wait_display(wait_spec: str | None) -> str | None:
    """Render the compact Wait-for row, marking turn entries as ``(turn)``."""
    if not wait_spec:
        return None
    try:
        parsed = parse_wait_spec(wait_spec)
    except WaitSpecError:
        return wait_spec
    if not parsed.turn_target_agents:
        return wait_spec
    turn_set = set(parsed.turn_target_agents)
    agent_set = set(parsed.agents)
    parts = [agent for agent in parsed.agents if agent not in turn_set]
    parts.extend(f"{agent} (turn)" for agent in parsed.agents if agent in turn_set)
    parts.extend(
        f"{agent} (turn)"
        for agent in parsed.turn_target_agents
        if agent not in agent_set
    )
    parts.extend(f"bead={bead_id}" for bead_id in parsed.beads)
    parts.extend(f"hood={hood}" for hood in parsed.hoods)
    return ",".join(parts)


def format_urgency_display(
    level: int | None, view: UrgencyLevelView | None, source: str | None
) -> str:
    """Render the Urgency row: ``U3 · Normal work · 24 units (default)``.

    *source* says what set a level that was not typed here.
    """
    text = f"U{level} · not a level of this machine" if view is None else str(view)
    return text if source is None else f"{text} ({source})"


def format_capacity_display(
    capacity: QueueCapacity | None,
    preview: WeightPreview,
    machine_limit: int | None,
    level: UrgencyLevelView | None = None,
) -> str:
    """Render the compact Capacity row for the custom approval modal.

    *level* is the urgency level that applies to the launch, if there is one.
    """
    if capacity is None:
        if preview.capacity_source == URGENCY_SOURCE:
            if level is None or level.limit is None:
                return "Default"
            return f"Default · {display_weight(level.limit)} units ({level.name})"
        if preview.capacity is None:
            return "Default"
        if preview.capacity_source == ROLE_LINE_SOURCE:
            limit = _format_role_line_capacity(preview.capacity, machine_limit)
        else:
            limit = _format_capacity(preview.capacity, preview.minimum, machine_limit)
        return f"Default · {limit} ({preview.capacity_source})"
    return _format_capacity(capacity, preview.minimum, machine_limit)


def _format_role_line_capacity(
    capacity: QueueCapacity, machine_limit: int | None
) -> str:
    """Render a role line's limit as the Agents tab does: ``0.5x = 16 units``."""
    if isinstance(capacity, QueueCapacityMultiplier):
        from sase.macro.queue_units import queue_multiplier_units

        units = queue_multiplier_units(capacity.value, machine_limit)
        if units is not None:
            return f"{capacity} = {display_weight(units)} units"
    return str(capacity)


def _format_capacity(
    capacity: QueueCapacity, min_weight: float, machine_limit: int | None
) -> str:
    if isinstance(capacity, QueueCapacityMultiplier):
        from sase.macro.queue_units import queue_multiplier_units

        units = queue_multiplier_units(capacity.value, machine_limit)
        if units is not None:
            return f"{capacity} ({display_weight(units)} units now)"
    if capacity == 1 and min_weight >= 1:
        return "1 (run alone)"
    return str(capacity)


def _format_provider_model_with_effort(
    provider: str | None,
    model: str,
    effort: str | None,
) -> str:
    """Format ``PROVIDER(model)`` with a uniform ``@ <effort>`` suffix."""
    from sase.llm_provider.registry import format_provider_model_label

    base = format_provider_model_label(provider, model)
    if effort:
        return f"{base} @ {effort}"
    return base


def _tale_followup_lane(
    plan_file: str | None,
) -> tuple[str | None, str, str | None, bool]:
    """Resolve the default follow-up model for the plan under review."""
    from sase.llm_provider.config import (
        MEDIUM_MODEL_ALIAS_NAME,
        role_model_directive_value,
    )
    from sase.llm_provider.registry import resolve_model_provider
    from sase.macro.effort import split_model_effort

    if plan_file:
        from sase.tale_followup_routing import validated_tale_followup_model_route

        try:
            route = validated_tale_followup_model_route(plan_file)
        except Exception:
            return None, "invalid tale plan", None, False
        clean_directive, effort = split_model_effort(route.directive)
        try:
            provider, model = resolve_model_provider(clean_directive)
        except Exception:
            return None, route.directive, effort, route.explicit_model
        return provider, model, effort, route.explicit_model
    directive = role_model_directive_value(MEDIUM_MODEL_ALIAS_NAME)
    clean_directive, effort = split_model_effort(directive)
    try:
        provider, model = resolve_model_provider(clean_directive)
    except Exception:
        return None, directive, effort, False
    return provider, model, effort, False


def model_display_label(
    coder_model: str | None,
    choice: PlanApprovalChoice,
    *,
    plan_file: str | None = None,
) -> str:
    """Format the follow-up model for display in the modal.

    When no model is chosen, the displayed default resolves to the model the
    handoff will actually use. Epic execution models live in plan frontmatter,
    so Epic approval has no follow-up-model picker lane.
    """
    from sase.llm_provider.registry import resolve_model_provider
    from sase.macro.effort import split_model_effort

    if coder_model is None:
        if choice in {"epic", "legend"}:
            return f"Configured by {choice} plan frontmatter"
        coder_provider, coder_lane_model, effort, explicit = _tale_followup_lane(
            plan_file
        )
        label = _format_provider_model_with_effort(
            coder_provider, coder_lane_model, effort
        )
        if explicit:
            return f"Plan model — {label}"
        return f"Follow-up — {label}"

    clean_coder_model, effort = split_model_effort(coder_model)
    provider, model = resolve_model_provider(clean_coder_model)
    return _format_provider_model_with_effort(provider, model, effort)
