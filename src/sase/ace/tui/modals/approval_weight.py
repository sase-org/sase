"""Weight previews for the coder and multi-phase approval choices."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from sase.core.runner_slots import (
    PLANNER_ROLE,
    WORKER_ROLE,
    TurnQueueWeight,
    resolve_turn_queue_weight,
)
from sase.core.runner_slots.queue_roles import (
    QueueRoles,
    merge_queue_roles,
    read_queue_roles,
)
from sase.macro.directive_edit import prompt_queue_weight
from sase.macro.directives import DirectiveError, extract_prompt_directives
from sase.macro.queue_directive import QueueCapacity, QueueCapacityMultiplier


#: Names a ``%queue(..., role=worker)`` line as what sets a default.
ROLE_LINE_SOURCE = "role line"


@dataclass(frozen=True)
class WeightPreview:
    label: str
    minimum: float
    # What applies when no capacity is typed, and what sets it.
    capacity: QueueCapacity | None = None
    capacity_source: str = "worker"


def display_weight(weight: float) -> str:
    """Keep fractional digits without a decimal suffix on whole units."""
    return str(weight).removesuffix(".0")


def _role_capacity(role: TurnQueueWeight) -> QueueCapacity | None:
    if role.capacity_multiplier is not None:
        return QueueCapacityMultiplier(role.capacity_multiplier)
    return role.capacity


def _capacity_source(role: TurnQueueWeight) -> str:
    return ROLE_LINE_SOURCE if role.capacity_source == "role_line" else "worker"


def _weight_source(role: TurnQueueWeight) -> str:
    return ROLE_LINE_SOURCE if role.source == "role_line" else "worker"


def _prompt_queue(prompt: str) -> tuple[QueueCapacity | None, QueueRoles]:
    """Read the capacity and the role lines that the additional prompt sets."""
    directives = extract_prompt_directives(prompt)[1]
    capacity: QueueCapacity | None = directives.queue_capacity
    if directives.queue_capacity_multiplier is not None:
        capacity = QueueCapacityMultiplier(directives.queue_capacity_multiplier)
    return capacity, directives.queue_roles


def weight_defaults(
    action_data: Mapping[str, str] | None, prompt: str, plan_file: str | None = None
) -> tuple[WeightPreview, WeightPreview]:
    """Resolve defaults once per prompt edit, off the UI thread."""
    from sase.axe.agent_meta import read_live_agent_meta
    from sase._plan_approval_artifacts import resolve_plan_action_project_name
    from sase.plan_approval_actions import resolve_plan_agent_artifacts_dir
    from sase.turns.settlement import project_name_from_artifacts_dir

    action_data = action_data or {}
    directory = resolve_plan_agent_artifacts_dir(action_data)
    project = (
        action_data.get("project_name")
        or (project_name_from_artifacts_dir(directory) if directory else None)
        or resolve_plan_action_project_name(action_data)
    )
    planner = read_live_agent_meta(directory) if directory else None
    queue_roles = read_queue_roles(planner)
    try:
        literal = prompt_queue_weight(prompt)
        capacity, prompt_roles = _prompt_queue(prompt)
    except DirectiveError:
        tale = WeightPreview("Invalid directive in Additional prompt", 0)
    else:
        coder = resolve_turn_queue_weight(
            predecessor=planner,
            turn_role=WORKER_ROLE,
            prompt_weight=literal,
            project=project,
            queue_roles=merge_queue_roles(queue_roles, prompt_roles),
        )
        if coder.source == "prompt":
            label = f"{display_weight(coder.weight)} (Additional prompt)"
        else:
            label = f"{display_weight(coder.weight)} ({_weight_source(coder)})"
        label = f"Default · {label}"
        if capacity is not None:
            tale = WeightPreview(label, coder.weight, capacity, "Additional prompt")
        else:
            tale = WeightPreview(
                label, coder.weight, _role_capacity(coder), _capacity_source(coder)
            )

    return tale, _multi_phase_default(plan_file, project, queue_roles)


def _multi_phase_default(
    plan_file: str | None, project: str | None, queue_roles: QueueRoles
) -> WeightPreview:
    """Preview the direct workers and any phases that plan first."""
    worker = resolve_turn_queue_weight(
        predecessor=None,
        turn_role=WORKER_ROLE,
        project=project,
        queue_roles=queue_roles,
    )
    label = f"{display_weight(worker.weight)} ({_weight_source(worker)})"
    minimum = worker.weight
    if _has_planners(plan_file):
        large = resolve_turn_queue_weight(
            predecessor=None,
            turn_role=PLANNER_ROLE,
            project=project,
            queue_roles=queue_roles,
        )
        if large.weight != worker.weight:
            label += f", large phases {display_weight(large.weight)}"
            minimum = min(minimum, large.weight)
    return WeightPreview(
        f"Default · {label}",
        minimum,
        _role_capacity(worker),
        _capacity_source(worker),
    )


def _has_planners(plan_file: str | None) -> bool:
    """Return whether any phases in *plan_file* plan first.

    A plan that cannot be read counts as one without large phases.
    """
    from sase.bead.work import phase_requires_plan
    from sase.sdd.plan_tiers import is_multi_phase_tier, read_plan_tier
    from sase.sdd.plan_validate import validate_plan_file

    path = Path(plan_file).expanduser() if plan_file else None
    tier = read_plan_tier(path) if path is not None else None
    if path is None or tier is None or not is_multi_phase_tier(tier):
        return False
    plan = validate_plan_file(path, tier, mode="launch").plan
    if plan is None:
        return False
    return any(phase_requires_plan(phase.size) for phase in plan.phases)
