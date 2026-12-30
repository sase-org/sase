"""Weight previews for the coder and multi-phase approval choices."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from sase.core.runner_slots import (
    CODER_WEIGHT_ROLE,
    EPIC_LAND_WEIGHT_ROLE,
    EPIC_PHASE_WEIGHT_ROLE,
    resolve_turn_queue_weight,
)
from sase.macro.directive_edit import prompt_queue_weight
from sase.macro.directives import DirectiveError


@dataclass(frozen=True)
class WeightPreview:
    label: str
    minimum: float


def display_weight(weight: float) -> str:
    """Keep fractional digits without a decimal suffix on whole units."""
    return str(weight).removesuffix(".0")


def weight_defaults(
    action_data: Mapping[str, str] | None, prompt: str, plan_file: str | None = None
) -> tuple[WeightPreview, WeightPreview]:
    """Resolve defaults once per prompt edit, off the UI thread."""
    from sase.axe.agent_meta import read_live_agent_meta
    from sase.plan_approval_actions import resolve_plan_agent_artifacts_dir

    directory = resolve_plan_agent_artifacts_dir(action_data or {})
    planner = read_live_agent_meta(directory) if directory else None
    try:
        literal = prompt_queue_weight(prompt)
    except DirectiveError:
        tale = WeightPreview("Invalid queue directive in Additional prompt", 0)
    else:
        coder = resolve_turn_queue_weight(
            predecessor=planner, turn_role=CODER_WEIGHT_ROLE, prompt_weight=literal
        )
        if coder.source == "prompt":
            label = f"{display_weight(coder.weight)} (Additional prompt)"
        elif coder.source == "role":
            label = f"{display_weight(coder.weight)} (coder)"
        elif coder.role in {EPIC_PHASE_WEIGHT_ROLE, EPIC_LAND_WEIGHT_ROLE}:
            source = "phase" if coder.role == EPIC_PHASE_WEIGHT_ROLE else "lander"
            label = f"{display_weight(coder.weight)} ({source})"
        else:
            label = "same as the planner"
        tale = WeightPreview(f"Default · {label}", coder.weight)

    return tale, _multi_phase_default(plan_file)


def _multi_phase_default(plan_file: str | None) -> WeightPreview:
    """Preview the phases and the lander that approving *plan_file* starts."""
    phase = resolve_turn_queue_weight(
        predecessor=None, turn_role=EPIC_PHASE_WEIGHT_ROLE
    )
    land = resolve_turn_queue_weight(predecessor=None, turn_role=EPIC_LAND_WEIGHT_ROLE)
    has_direct, has_planners = _phase_kinds(plan_file)
    if phase.source != "role" and land.source != "role":
        return WeightPreview("Default · 1", min(phase.weight, land.weight))
    if not has_planners:
        if phase.weight == land.weight:
            label = f"{display_weight(phase.weight)} (phases and lander)"
        else:
            label = (
                f"phases {display_weight(phase.weight)}, "
                f"lander {display_weight(land.weight)}"
            )
        return WeightPreview(f"Default · {label}", min(phase.weight, land.weight))
    # A large phase plans first, so it has no role and weighs what a planner does.
    large = resolve_turn_queue_weight(predecessor=None, turn_role=None)
    groups = [("large phases", large.weight), ("lander", land.weight)]
    if has_direct:
        groups.insert(0, ("phases", phase.weight))
    label = ", ".join(f"{name} {display_weight(weight)}" for name, weight in groups)
    return WeightPreview(f"Default · {label}", min(weight for _, weight in groups))


def _phase_kinds(plan_file: str | None) -> tuple[bool, bool]:
    """Return whether *plan_file* has phases that implement, and that plan first.

    A plan that cannot be read counts as one without large phases.
    """
    from sase.bead.work import phase_requires_plan
    from sase.sdd.plan_tiers import is_multi_phase_tier, read_plan_tier
    from sase.sdd.plan_validate import validate_plan_file

    path = Path(plan_file).expanduser() if plan_file else None
    tier = read_plan_tier(path) if path is not None else None
    if path is None or tier is None or not is_multi_phase_tier(tier):
        return True, False
    plan = validate_plan_file(path, tier, mode="launch").plan
    if plan is None:
        return True, False
    planners = {phase_requires_plan(phase.size) for phase in plan.phases}
    return False in planners, True in planners
