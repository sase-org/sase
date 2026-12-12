"""Public import facade for stage-time escalation conversion."""

from __future__ import annotations

from sase.agent._escalation_stage_lifecycle import (
    forward_escalation_incident,
    maybe_resolve_escalation_incident,
)
from sase.agent._escalation_stage_plans import (
    PLAN_TRIGGERS,
    PlanStagedDecision,
    stage_plan_handoff,
)
from sase.agent._escalation_stage_questions import stage_question_handoff
from sase.agent._escalation_stage_shared import (
    ESCALATION_NAME_TOKEN,
    FORWARD_CATEGORIES,
    FORWARD_CATEGORY_DEFAULT,
    StagedBoundary,
    asker_rank_fields,
)

__all__ = [
    "ESCALATION_NAME_TOKEN",
    "FORWARD_CATEGORIES",
    "FORWARD_CATEGORY_DEFAULT",
    "PLAN_TRIGGERS",
    "PlanStagedDecision",
    "StagedBoundary",
    "maybe_resolve_escalation_incident",
    "forward_escalation_incident",
    "stage_plan_handoff",
    "stage_question_handoff",
]
