"""Wait, queue, and auto-mode prompt directive edits."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ._directive_collect import collect_queue_directive_occurrences
from ._directive_edit_core import (
    format_directive_arg,
    protect_ignored_regions,
    set_prompt_directive,
)
from ._exceptions import DirectiveError
from .queue_role_lines import add_job_lines, take_queue_role_lines
from .queue_directive import (
    QueueCapacity,
    QueueCapacityMultiplier,
    format_queue_directive,
    raise_capacity_to_weight,
)
from .urgency_directive import set_prompt_urgency

AutoMode = Literal["plan", "tale", "epic"]


@dataclass(frozen=True)
class PromptWaitDirective:
    """Canonical wait directive payload used by prompt rewrite callers."""

    agents: tuple[str, ...] = ()
    time_token: str | None = None
    capacity: int | None = None
    priority: int | None = None
    weight: float | None = None
    beads: tuple[str, ...] = ()
    hoods: tuple[str, ...] = ()
    capacity_multiplier: float | None = None
    epic_follow_agents: tuple[str, ...] | None = None
    turn_target_agents: tuple[str, ...] = ()
    #: An omitted capacity or priority keeps the one that the prompt has, unless
    #: the edit removed it.
    clear_capacity: bool = False
    clear_priority: bool = False

    def __bool__(self) -> bool:
        return bool(
            self.agents
            or self.time_token
            or self.capacity is not None
            or self.capacity_multiplier is not None
            or self.priority is not None
            or self.weight is not None
            or self.beads
            or self.hoods
            or self.epic_follow_agents
            or self.turn_target_agents
        )


def set_prompt_auto_mode(prompt: str, mode: AutoMode | None) -> str:
    """Return *prompt* with the requested canonical ``%auto`` directive."""
    replacement = None
    if mode == "plan":
        replacement = "%auto"
    elif mode is not None:
        replacement = f"%auto:{mode}"
    return set_prompt_directive(prompt, {"auto"}, replacement)


def set_prompt_wait(
    prompt: str,
    wait_spec: PromptWaitDirective | None,
) -> str:
    """Return *prompt* with dependency/time ``%wait`` rewritten."""
    replacement = _format_wait_directive(wait_spec) if wait_spec else None
    return set_prompt_directive(
        prompt,
        {"wait"},
        replacement,
        remove_deprecated=True,
        remove_time_macros=True,
    )


def set_prompt_wait_and_queue(
    prompt: str,
    wait_spec: PromptWaitDirective | None,
) -> str:
    """Return *prompt* with wait and plain queue directives rewritten.

    Role lines stay, because they are about later turns and not this launch.
    """
    prompt, role_lines = take_queue_role_lines(prompt)
    wait_replacement = _format_wait_directive(wait_spec) if wait_spec else None
    priority, weight = _existing_queue_priority_and_weight(prompt)
    if wait_spec is None or wait_spec.clear_priority:
        priority = None
    if wait_spec is not None and wait_spec.priority is not None:
        priority = wait_spec.priority
    if wait_spec is not None and wait_spec.weight is not None:
        weight = wait_spec.weight
    if wait_spec is None:
        capacity: int | None = None
        capacity_multiplier: float | None = None
    elif wait_spec.capacity is not None or wait_spec.capacity_multiplier is not None:
        capacity = wait_spec.capacity
        capacity_multiplier = wait_spec.capacity_multiplier
    elif wait_spec.clear_capacity:
        capacity = capacity_multiplier = None
    else:
        capacity, capacity_multiplier = _existing_queue_capacity(prompt)
    queue_replacement = format_queue_directive(
        capacity=capacity,
        capacity_multiplier=capacity_multiplier,
        priority=priority,
        weight=weight,
    )
    replacement = (
        "\n".join(part for part in (wait_replacement, queue_replacement) if part)
        or None
    )
    rewritten = set_prompt_directive(
        prompt,
        {"wait", "queue"},
        replacement,
        remove_deprecated=True,
        remove_time_macros=True,
    )
    return add_job_lines(rewritten, role_lines)


def pick_prompt_urgency(
    prompt: str,
    level: int | None,
    *,
    clear_capacity: bool = False,
    clear_priority: bool = False,
) -> str:
    """Return *prompt* with the *level* that was picked for its agent, or none.

    A picked level can replace the limit and the priority that the prompt gave the
    agent. Its weight and its role lines stay.
    """
    rewritten = set_prompt_urgency(prompt, level)
    if not (clear_capacity or clear_priority):
        return rewritten
    rest, role_lines = take_queue_role_lines(rewritten)
    priority, weight = _existing_queue_priority_and_weight(rest)
    capacity, multiplier = _existing_queue_capacity(rest)
    edited = set_prompt_directive(
        rest,
        {"queue"},
        format_queue_directive(
            capacity=None if clear_capacity else capacity,
            capacity_multiplier=None if clear_capacity else multiplier,
            priority=None if clear_priority else priority,
            weight=weight,
        ),
    )
    return add_job_lines(edited, role_lines)


def set_prompt_queue(
    prompt: str,
    *,
    capacity: int | None,
    priority: int | None,
    weight: float | None = None,
    capacity_multiplier: float | None = None,
) -> str:
    """Return *prompt* with only its plain queue directives rewritten."""
    prompt, role_lines = take_queue_role_lines(prompt)
    resolved_weight = weight if weight is not None else prompt_queue_weight(prompt)
    resolved_capacity = capacity
    resolved_multiplier = capacity_multiplier
    if resolved_capacity is None and resolved_multiplier is None:
        resolved_capacity, resolved_multiplier = _existing_queue_capacity(prompt)
    rewritten = set_prompt_directive(
        prompt,
        {"queue"},
        format_queue_directive(
            capacity=resolved_capacity,
            capacity_multiplier=resolved_multiplier,
            priority=priority,
            weight=resolved_weight,
        ),
        remove_deprecated=False,
        remove_time_macros=False,
    )
    return add_job_lines(rewritten, role_lines)


def set_prompt_queue_capacity(
    prompt: str,
    capacity: QueueCapacity | None = None,
    *,
    weight: float | None = None,
    inherited_weight: float | None = None,
) -> str:
    """Apply only the reviewer's queue edits, preserving authored priority.

    Inherited weight sets a floor for admission but must remain implicit. A
    floor that is not an integer stays out of the prompt: admission lifts the
    budget to exactly that weight.
    """
    if capacity is None and weight is None:
        return prompt
    priority, authored_weight = _existing_queue_priority_and_weight(prompt)
    if weight is None:
        weight = authored_weight
    effective_weight = weight if weight is not None else inherited_weight
    if effective_weight is None:
        effective_weight = 1.0
    try:
        return set_prompt_queue(
            prompt,
            capacity=raise_capacity_to_weight(capacity, effective_weight)
            if isinstance(capacity, int)
            else None,
            capacity_multiplier=capacity.value
            if isinstance(capacity, QueueCapacityMultiplier)
            else None,
            priority=priority,
            weight=weight,
        )
    except ValueError as exc:
        # A finite weight may still exceed the largest representable budget.
        raise DirectiveError(str(exc)) from exc


def _format_wait_directive(
    wait_spec: PromptWaitDirective | None,
) -> str | None:
    if not wait_spec:
        return None
    from ._directive_types import WAIT_FOR_EPIC_DEFAULT

    turn_set = set(wait_spec.turn_target_agents)
    session_agents = [agent for agent in wait_spec.agents if agent not in turn_set]
    turn_agents = [agent for agent in wait_spec.agents if agent in turn_set]
    follow = set(wait_spec.epic_follow_agents or ())
    if wait_spec.epic_follow_agents is None:
        # Every session agent uses the default: one plain occurrence, no keyword.
        main_agents = list(session_agents)
        off_agents: list[str] = []
        follow_agents: list[str] = []
    elif WAIT_FOR_EPIC_DEFAULT:
        # The positive list stays in the main occurrence and explicit-false
        # agents split out instead. Turn-target agents never follow.
        main_agents = [a for a in session_agents if a in follow]
        off_agents = [a for a in session_agents if a not in follow]
        follow_agents = []
    else:
        main_agents = [a for a in session_agents if a not in follow]
        off_agents = []
        follow_agents = [a for a in session_agents if a in follow]
    groups: list[list[str]] = []
    if main_agents:
        groups.append([format_directive_arg(agent) for agent in main_agents])
    if off_agents:
        off_parts = [format_directive_arg(agent) for agent in off_agents]
        off_parts.append("for_epic=false")
        groups.append(off_parts)
    if follow_agents:
        follow_parts = [format_directive_arg(agent) for agent in follow_agents]
        follow_parts.append("for_epic=true")
        groups.append(follow_parts)
    if turn_agents:
        turn_parts = [format_directive_arg(agent) for agent in turn_agents]
        turn_parts.append("target=turn")
        groups.append(turn_parts)
    if wait_spec.time_token:
        time_part = f"time={wait_spec.time_token}"
        if groups:
            groups[0].append(time_part)
        else:
            groups.append([time_part])
    directives = [f"%wait({', '.join(parts)})" for parts in groups if parts]
    directives.extend(
        f"%wait(bead={format_directive_arg(bead)})" for bead in wait_spec.beads
    )
    directives.extend(
        f"%wait(hood={format_directive_arg(hood)})" for hood in wait_spec.hoods
    )
    return "\n".join(directives) if directives else None


def _existing_queue_capacity(prompt: str) -> tuple[int | None, float | None]:
    """Return the authored integer/multiplier capacity already in *prompt*."""
    protected, _restore = protect_ignored_regions(prompt)
    occurrences = collect_queue_directive_occurrences(protected)
    if not occurrences:
        return None, None

    from .queue_directive import collect_queue_fields

    payload = collect_queue_fields(occurrences)
    errors = payload.get("errors")
    if isinstance(errors, list) and errors:
        return None, None
    fields = payload.get("fields")
    if not isinstance(fields, dict):
        return None, None
    raw_capacity = fields.get(
        "capacity",
        fields.get("queue_capacity", fields.get("runners")),
    )
    capacity = int(raw_capacity) if raw_capacity is not None else None
    raw_multiplier = fields.get("queue_capacity_multiplier")
    multiplier = float(raw_multiplier) if raw_multiplier is not None else None
    if capacity is not None and multiplier is not None:
        return capacity, None
    return capacity, multiplier


def prompt_queue_weight(prompt: str) -> float | None:
    """Read a literal queue weight, leaving ignored regions untouched."""
    return _existing_queue_priority_and_weight(prompt)[1]


def _existing_queue_priority_and_weight(
    prompt: str,
) -> tuple[int | None, float | None]:
    protected, _restore = protect_ignored_regions(prompt)
    occurrences = collect_queue_directive_occurrences(protected)
    if not occurrences:
        return None, None

    from .queue_directive import collect_queue_fields

    payload = collect_queue_fields(occurrences)
    errors = payload.get("errors")
    if isinstance(errors, list) and errors:
        first = errors[0]
        if isinstance(first, dict):
            message = str(first.get("message") or "Invalid %queue directive.")
        else:
            message = "Invalid %queue directive."
        raise DirectiveError(message)
    fields = payload.get("fields")
    if not isinstance(fields, dict):
        return None, None
    priority = fields.get("priority")
    weight = fields.get("weight")
    return (
        int(priority) if priority is not None else None,
        float(weight) if weight is not None else None,
    )
