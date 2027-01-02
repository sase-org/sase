"""Per-segment ``--capacity`` resolution for epic ``sase bead work``.

``sase bead work --capacity N`` stamps a ``%queue(capacity=...)`` budget into
every phase and land segment. Admission lifts a budget below an agent's weight
to exactly that weight, so a uniform ``N=1`` stays satisfiable for every agent.

A multiplier or fraction stays in the segment. Admission scales it against the
live machine limit on every poll. The current limit is read once to report
the budget and the agents that are heavier than it.

This module probes only the queue-relevant macro text (never ``%id``,
``%clan``, ``%w``, ``%model``, or VCS prefixes) to report which agents run on
more than the requested budget. For an integer budget, an authored integer
weight is also written into the segment.
A fractional weight, or one from a role, is not: rounding would
let the agent start beside load it has to wait for, and the setting can change
before the agent starts. An explicit weight applies uniformly. A macro that already
sets an overridden field fails preflight before any agent launches.

Role lines (``--queue``) are the same in every segment, so the resolution carries
them once. See :func:`sase.bead.work_queue_flags.epic_prompt_queue_roles`. The
urgency level (``--urgency``) is the same in every segment too, and it is probed with
them, so a macro that names another level also fails here.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, NamedTuple

from sase.bead.work import EpicWorkPlan, phase_requires_plan
from sase.bead.work_queue_flags import epic_prompt_queue_roles
from sase.config.core import get_max_running_agents
from sase.core.runner_slots import (
    WORKER_ROLE,
    resolve_turn_queue_weight,
)
from sase.core.runner_slots.queue_roles import (
    QueueRoles,
    merge_queue_roles,
    queue_role_lines,
)
from sase.macro._exceptions import MacroError
from sase.macro.directives import extract_prompt_directives
from sase.macro.processor import (
    LAUNCH_DEFERRED_MACRO_NAMES,
    process_macro_references,
)
from sase.macro.queue_directive import (
    QueueCapacity,
    QueueCapacityMultiplier,
    format_queue_directive,
    raise_capacity_to_weight,
)
from sase.macro.queue_units import multiplier_capacity_preview, queue_multiplier_units
from sase.macro.urgency_directive import format_urgency_directive
from sase.macro.workflow_models import Workflow

if TYPE_CHECKING:
    from sase.macro._directive_types import PromptDirectives
    from sase.macro.models import Macro


class _RaisedQueueCapacity(NamedTuple):
    """One agent whose effective budget is higher than the requested one."""

    agent_name: str
    requested: QueueCapacity
    effective: float
    weight: float


@dataclass(frozen=True)
class _EpicQueueCapacityResolution:
    """Per-agent authored capacities for one epic launch.

    ``segment_capacity`` is empty when ``capacity`` was omitted, so default
    launches without either override pay no expansion cost. ``queue_roles`` are
    the role lines of every segment. ``machine_limit`` is set only for a
    multiplier whose limit could be read.
    """

    segment_capacity: Mapping[str, QueueCapacity]
    raised: tuple[_RaisedQueueCapacity, ...]
    machine_limit: int | None = None
    queue_roles: QueueRoles = field(default_factory=dict)


class EpicQueueCapacityConflictError(ValueError):
    """Composed queue fields for one epic segment cannot be admitted."""

    def __init__(
        self,
        message: str,
        *,
        agent_name: str,
        macro_name: str,
    ) -> None:
        super().__init__(message)
        self.agent_name = agent_name
        self.macro_name = macro_name


@dataclass(frozen=True)
class _AuthoredQueueFields:
    weight: float | None
    capacity: QueueCapacity | None
    role: str | None
    queue_roles: QueueRoles


def _queue_probe_text(
    *,
    macro_name: str,
    macro_arg: str,
    capacity: QueueCapacity | None = None,
    weight: float | None = None,
    queue_roles: QueueRoles | None = None,
    urgency: int | None = None,
    include_plan: bool = False,
) -> str:
    """Return the queue-relevant probe for one epic segment."""
    lines: list[str] = []
    if capacity is not None or weight is not None:
        formatted = format_queue_directive(capacity=capacity, weight=weight)
        if formatted:
            lines.append(formatted)
    if urgency is not None:
        lines.append(format_urgency_directive(urgency))
    lines.extend(queue_role_lines(queue_roles or {}))
    lines.append(f"#{macro_name}:{macro_arg}")
    if include_plan:
        lines.append("#plan")
    return "\n".join(lines)


def _probe_segment_queue_fields(
    probe_text: str,
    *,
    extra_macros: Mapping[str, Macro] | None = None,
    cache: dict[str, PromptDirectives] | None = None,
) -> PromptDirectives:
    """Expand *probe_text* and extract its queue directives.

    Results are cached by the exact probe input so a many-phase epic expands
    each distinct macro shape once rather than once per phase.
    """
    if cache is not None and probe_text in cache:
        return cache[probe_text]
    extras = dict(extra_macros) if extra_macros is not None else None
    expanded = process_macro_references(
        probe_text,
        extra_macros=extras,
        defer_macro_names=LAUNCH_DEFERRED_MACRO_NAMES,
        raise_on_error=True,
    )
    _cleaned, directives = extract_prompt_directives(expanded)
    if cache is not None:
        cache[probe_text] = directives
    return directives


def format_multiplier_capacity_line(
    capacity: QueueCapacityMultiplier, machine_limit: int | None
) -> str:
    """Render the work-plan summary line for a multiplier budget."""
    preview = multiplier_capacity_preview(capacity, machine_limit)
    if preview is None:
        preview = f"{capacity} of this machine's limit"
    return f"  Capacity: {preview}"


def read_machine_limit() -> int | None:
    """Return the live machine limit, or ``None`` when it cannot be read.

    The limit is only reported here. Admission reads it again and handles an
    unreadable one itself, so a failure must not stop the launch.
    """
    try:
        return get_max_running_agents()
    except Exception:
        return None


def format_raised_capacity_line(entry: _RaisedQueueCapacity) -> str:
    """Render one work-plan summary line for a raised segment budget."""
    return (
        f"  Capacity: requested {entry.requested} · {entry.agent_name} "
        f"raised to {entry.effective:g} (queue weight {_format_weight(entry.weight)})"
    )


def resolve_epic_queue_capacities(
    plan: EpicWorkPlan,
    work_phase_macro: Workflow,
    land_epic_macro: Workflow,
    capacity: QueueCapacity | None,
    *,
    weight: float | None = None,
    queue_roles: QueueRoles | None = None,
    urgency: int | None = None,
    project: str | None = None,
    extra_macros: Mapping[str, Macro] | None = None,
) -> _EpicQueueCapacityResolution:
    """Probe each segment and return per-agent capacities to author.

    When no override is supplied this returns an empty mapping and does not
    expand macros. Remaining queue conflicts raise
    :class:`EpicQueueCapacityConflictError` naming the agent and macro.
    """
    if capacity is None and weight is None and urgency is None and not queue_roles:
        return _EpicQueueCapacityResolution(
            segment_capacity=MappingProxyType({}),
            raised=(),
        )

    role_lines = epic_prompt_queue_roles(capacity, weight, queue_roles)
    machine_limit: int | None = None
    if any("queue_capacity_multiplier" in fields for fields in role_lines.values()):
        machine_limit = read_machine_limit()
    requested_units: float | None
    if isinstance(capacity, QueueCapacityMultiplier):
        requested_units = queue_multiplier_units(capacity.value, machine_limit)
    else:
        requested_units = capacity

    role_weights: dict[tuple[str, str | None], float] = {}
    probe_cache: dict[str, PromptDirectives] = {}
    authored_by_shape: dict[tuple[str, bool], _AuthoredQueueFields] = {}
    composed_ok: set[tuple[str, bool, QueueCapacity | None]] = set()
    mapping: dict[str, QueueCapacity] = {}
    raised: list[_RaisedQueueCapacity] = []

    for agent_name, macro_name, refs, role in _segment_specs(
        plan, work_phase_macro, land_epic_macro
    ):
        include_plan = "#plan" in refs
        shape = (macro_name, include_plan)
        authored = authored_by_shape.get(shape)
        if authored is None:
            authored = _authored_fields(
                "\n".join(refs),
                agent_name=agent_name,
                macro_name=macro_name,
                extra_macros=extra_macros,
                cache=probe_cache,
            )
            authored_by_shape[shape] = authored
        if weight is not None and authored.weight is not None:
            raise EpicQueueCapacityConflictError(
                f"{agent_name} ({macro_name}) authors "
                f"%queue(weight={authored.weight}) which conflicts "
                f"with --weight {weight}",
                agent_name=agent_name,
                macro_name=macro_name,
            )
        if capacity is not None and authored.capacity is not None:
            raise EpicQueueCapacityConflictError(
                f"{agent_name} ({macro_name}) authors "
                f"%queue(capacity={authored.capacity}) which conflicts "
                f"with --capacity {capacity}",
                agent_name=agent_name,
                macro_name=macro_name,
            )
        rendered = capacity
        effective_weight = weight if weight is not None else authored.weight
        if effective_weight is None:
            # A phase that plans first gets its role from ``#plan``.
            role = role or authored.role
            # Only the macro and its own role lines differ between two segments.
            role_key = (macro_name, role)
            if role_key not in role_weights:
                role_weights[role_key] = resolve_turn_queue_weight(
                    predecessor=None,
                    turn_role=role,
                    project=project,
                    queue_roles=merge_queue_roles(role_lines, authored.queue_roles),
                ).weight
            effective_weight = role_weights[role_key]
        elif isinstance(capacity, int):
            rendered = raise_capacity_to_weight(capacity, effective_weight)
        composed_key = (macro_name, include_plan, rendered)
        if composed_key not in composed_ok:
            composed = _queue_probe_text(
                macro_name=macro_name,
                macro_arg=_macro_arg(refs[0]),
                capacity=rendered,
                weight=weight,
                queue_roles=role_lines,
                urgency=urgency,
                include_plan=include_plan,
            )
            _probe_named(
                composed,
                agent_name=agent_name,
                macro_name=macro_name,
                extra_macros=extra_macros,
                cache=probe_cache,
            )
            composed_ok.add(composed_key)
        if rendered is not None:
            mapping[agent_name] = rendered
        if (
            capacity is not None
            and requested_units is not None
            and effective_weight > requested_units
        ):
            raised.append(
                _RaisedQueueCapacity(
                    agent_name, capacity, effective_weight, effective_weight
                )
            )

    return _EpicQueueCapacityResolution(
        segment_capacity=MappingProxyType(mapping),
        raised=tuple(raised),
        machine_limit=machine_limit,
        queue_roles=role_lines,
    )


def _segment_specs(
    plan: EpicWorkPlan,
    work_phase_macro: Workflow,
    land_epic_macro: Workflow,
) -> tuple[tuple[str, str, tuple[str, ...], str | None], ...]:
    """Return each segment's agent, macro, probe references, and weight role.

    A phase that plans first has no role from the host; ``epic_weight_role``
    decides the same for the launched agent. Its prompt names one instead.
    """
    specs: list[tuple[str, str, tuple[str, ...], str | None]] = []
    for wave in plan.waves:
        for assignment in wave:
            refs = [f"#{work_phase_macro.name}:{assignment.bead_id}"]
            role: str | None = WORKER_ROLE
            if phase_requires_plan(assignment.size):
                refs.append("#plan")
                role = None
            specs.append(
                (
                    assignment.agent_name,
                    work_phase_macro.name,
                    tuple(refs),
                    role,
                )
            )
    specs.append(
        (
            plan.land_agent_name,
            land_epic_macro.name,
            (f"#{land_epic_macro.name}:{plan.epic_id}",),
            WORKER_ROLE,
        )
    )
    return tuple(specs)


def _authored_fields(
    probe_text: str,
    *,
    agent_name: str,
    macro_name: str,
    extra_macros: Mapping[str, Macro] | None,
    cache: dict[str, PromptDirectives],
) -> _AuthoredQueueFields:
    directives = _probe_named(
        probe_text,
        agent_name=agent_name,
        macro_name=macro_name,
        extra_macros=extra_macros,
        cache=cache,
    )
    capacity: QueueCapacity | None = directives.wait_runners
    if capacity is None and directives.queue_capacity_multiplier is not None:
        capacity = QueueCapacityMultiplier(directives.queue_capacity_multiplier)
    return _AuthoredQueueFields(
        weight=directives.queue_weight if directives.queue_weight_explicit else None,
        capacity=capacity,
        role=directives.agent_role,
        queue_roles=directives.queue_roles,
    )


def _probe_named(
    probe_text: str,
    *,
    agent_name: str,
    macro_name: str,
    extra_macros: Mapping[str, Macro] | None,
    cache: dict[str, PromptDirectives],
) -> PromptDirectives:
    try:
        return _probe_segment_queue_fields(
            probe_text,
            extra_macros=extra_macros,
            cache=cache,
        )
    except MacroError as exc:
        raise EpicQueueCapacityConflictError(
            f"{agent_name} ({macro_name}): {exc}",
            agent_name=agent_name,
            macro_name=macro_name,
        ) from exc


def _macro_arg(ref_line: str) -> str:
    _name, separator, argument = ref_line.partition(":")
    if separator:
        return argument
    return ""


def _format_weight(weight: float) -> str:
    if weight == int(weight):
        return f"{weight:.1f}"
    return f"{weight:g}"
