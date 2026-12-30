"""Constants, the tier type, and small helpers shared by the plan gate modules."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, cast

from sase.notification_gates.models import GateGroup

PLAN_EDIT_OPERATION_ID = "edit_plan"
PLAN_RESOURCE_PATH = "plan.md"
PLAN_CONTINUATION_MODE = "agent_plan"
PLAN_APPROVE_OPTION_ID = "approve"
PLAN_COMMIT_OPTION_ID = "commit"
PLAN_REJECT_OPTION_ID = "reject"
PLAN_FEEDBACK_OPTION_ID = "feedback"

TALE_PLAN_SUBMIT_GROUP = GateGroup(
    options=(PLAN_APPROVE_OPTION_ID, PLAN_COMMIT_OPTION_ID),
    label="Tale",
    icon="✅",
)

PlanGateTier = Literal["tale", "epic", "legend"]


def authored_tier_from_payload(
    payload: Mapping[str, Any] | None, kind: str
) -> PlanGateTier:
    """Return the authored plan tier pinned in a gate payload.

    The shared ``epic_plan`` transport carries both epic and legend gates;
    ``payload["authored_tier"]`` tells them apart. Legacy bundles without
    an authored tier fall back to the transport kind.
    """
    raw = payload.get("authored_tier") if isinstance(payload, Mapping) else None
    if raw in ("tale", "epic", "legend"):
        return cast(PlanGateTier, raw)
    return "epic" if kind == "epic_plan" else "tale"


#: Shared approval capacity bounds. Tales require a positive budget for
#: the coder's authored ``%queue(capacity=N)`` directive.
PLAN_GATE_CAPACITY_SCHEMA: dict[str, object] = {
    "type": "integer",
    "minimum": 0,
    "maximum": 4_294_967_295,
}


def plan_gate_optional_text(value: object) -> str | None:
    """Return *value* stripped, or ``None`` if it is blank or not a string."""
    return value.strip() or None if isinstance(value, str) else None


def plan_gate_optional_capacity(value: object) -> int | None:
    """Return a validated capacity budget, or ``None`` when omitted."""
    if value is None:
        return None
    from sase.macro.queue_directive import validate_queue_capacity

    return validate_queue_capacity(value)


def plan_gate_optional_weight(value: object) -> float | None:
    """Validate a JSON number with the same queue parser as the prompt."""
    if value is None:
        return None
    from sase.macro.queue_directive import validate_queue_weight

    if not isinstance(value, (int, float)):
        raise ValueError("Weight must be a non-negative finite number.")
    return validate_queue_weight(value)
