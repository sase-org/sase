"""Weight previews for the coder and multi-phase approval choices."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from sase.core.runner_slots import (
    WORKER_ROLE,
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
    from sase.turns.settlement import project_name_from_artifacts_dir

    directory = resolve_plan_agent_artifacts_dir(action_data or {})
    project = (action_data or {}).get("project_name") or (
        project_name_from_artifacts_dir(directory) if directory else None
    )
    planner = read_live_agent_meta(directory) if directory else None
    try:
        literal = prompt_queue_weight(prompt)
    except DirectiveError:
        tale = WeightPreview("Invalid queue directive in Additional prompt", 0)
    else:
        coder = resolve_turn_queue_weight(
            predecessor=planner,
            turn_role=WORKER_ROLE,
            prompt_weight=literal,
            project=project,
        )
        if coder.source == "prompt":
            label = f"{display_weight(coder.weight)} (Additional prompt)"
        else:
            label = f"{display_weight(coder.weight)} (worker)"
        tale = WeightPreview(f"Default · {label}", coder.weight)

    return tale, _multi_phase_default(plan_file, project)


def _multi_phase_default(plan_file: str | None, project: str | None) -> WeightPreview:
    """Preview the direct workers and any phases that plan first."""
    worker = resolve_turn_queue_weight(
        predecessor=None, turn_role=WORKER_ROLE, project=project
    )
    label = f"{display_weight(worker.weight)} (worker)"
    minimum = worker.weight
    if _has_planners(plan_file):
        large = resolve_turn_queue_weight(
            predecessor=None, turn_role=None, project=project
        )
        if large.weight != worker.weight:
            label += f", large phases {display_weight(large.weight)}"
            minimum = min(minimum, large.weight)
    return WeightPreview(f"Default · {label}", minimum)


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
