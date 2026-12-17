"""Draft-local filtering for inherited raw placeholder fields."""

from __future__ import annotations

from sase.agent.prompt_placeholder_inputs import PromptInputPlan


def filter_inherited_placeholder_fields(
    plan: PromptInputPlan,
    inherited_labels: frozenset[str],
) -> PromptInputPlan:
    """Remove labels inherited by a relaunch draft from a raw-field plan."""
    if not inherited_labels or not plan.placeholders:
        return plan
    return PromptInputPlan(
        placeholders=tuple(
            field for field in plan.placeholders if field.text not in inherited_labels
        ),
        declared=plan.declared,
    )


__all__ = ["filter_inherited_placeholder_fields"]
