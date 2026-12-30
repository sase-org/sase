"""Coder placement, model directive, and bead helpers for direct approval."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from sase.main.plan_direct_approval_types import DirectApprovalRefusal
from sase.plan_placement import CoderPlacement, place_coder
from sase.plan_target import read_plan_bead

if TYPE_CHECKING:
    from sase.sdd.plan_validate import PlanValidationResult


def resolve_placement(
    planner: str | None,
    project: str,
    history: object,
    *,
    plan_name: str = "",
    recovery: bool = False,
) -> CoderPlacement | DirectApprovalRefusal:
    placement = place_coder(
        planner, project, planner_artifacts_dir=_planner_artifacts_dir(history)
    )
    first_coder = placement.suffix == "code"
    if placement.planner_is_running and first_coder and not recovery:
        return DirectApprovalRefusal(
            code="planner_running",
            header=f"\u2717 {plan_name or 'plan'}'s planner {planner} is still running",
            detail_lines=(
                "Its approval gate may still appear \u2014 check with: sase plan list",
            ),
            hints=("sase plan list",),
        )
    return placement


def resolve_model_directive(
    source_path: Path,
    coder_model: str | None,
    coder_prompt: str | None,
    *,
    validation: PlanValidationResult | None = None,
) -> str:
    if coder_prompt and _has_custom_prompt_model(coder_prompt):
        # The -p text already carries the directive; no prefix is added.
        return ""
    if coder_model:
        if coder_model.strip() == "worker":
            return _tale_model_directive(source_path, validation=validation)
        try:
            from sase.llm_provider.model_alias_config import (
                format_model_directive_value,
            )

            return format_model_directive_value(coder_model.strip())
        except Exception:
            return coder_model.strip()
    return _tale_model_directive(source_path, validation=validation)


def resolve_bead(
    source_path: Path, placement: CoderPlacement, project: str
) -> str | None:
    if placement.mode != "standalone":
        return None
    bead = read_plan_bead(source_path, project)
    if bead is None or bead.state in ("closed", "missing"):
        return None
    return bead.id


def _planner_artifacts_dir(history: object) -> str | None:
    action_data = getattr(history, "action_data", None)
    if not isinstance(action_data, dict):
        return None
    try:
        from sase._plan_approval_artifacts import resolve_plan_agent_artifacts_dir

        return resolve_plan_agent_artifacts_dir(action_data)
    except Exception:
        return None


def _has_custom_prompt_model(coder_prompt: str) -> bool:
    try:
        from sase.axe.run_agent_exec_plan_accept_models import custom_coder_prompt_model

        return custom_coder_prompt_model(coder_prompt) is not None
    except Exception:
        return False


def _tale_model_directive(
    source_path: Path,
    *,
    validation: PlanValidationResult | None = None,
) -> str:
    from sase.tale_followup_routing import (
        tale_followup_model_route_from_plan,
        validated_tale_followup_model_directive,
    )

    if validation is not None and validation.plan is not None:
        return tale_followup_model_route_from_plan(
            validation.plan, plan_label=str(source_path)
        ).directive
    return validated_tale_followup_model_directive(source_path)


__all__ = ["resolve_bead", "resolve_model_directive", "resolve_placement"]
