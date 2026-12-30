"""Weight previews for the coder and multi-phase approval choices."""

from collections.abc import Mapping
from dataclasses import dataclass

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
    action_data: Mapping[str, str] | None, prompt: str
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

    phase = resolve_turn_queue_weight(
        predecessor=None, turn_role=EPIC_PHASE_WEIGHT_ROLE
    )
    land = resolve_turn_queue_weight(predecessor=None, turn_role=EPIC_LAND_WEIGHT_ROLE)
    if phase.weight != land.weight:
        label = f"phases {display_weight(phase.weight)}, lander {display_weight(land.weight)}"
    elif phase.source == "role" or land.source == "role":
        label = f"{display_weight(phase.weight)} (phases and lander)"
    else:
        label = "1"
    return tale, WeightPreview(f"Default · {label}", min(phase.weight, land.weight))
