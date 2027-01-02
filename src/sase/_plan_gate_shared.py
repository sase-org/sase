"""Constants, the tier type, and small helpers shared by the plan gate modules."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal, cast

from sase.notification_gates.models import GateGroup

if TYPE_CHECKING:
    from sase.macro.queue_directive import QueueCapacity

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
    "type": ["integer", "string"],
    "minimum": 0,
    "maximum": 4_294_967_295,
    # Require a suffix even for whole-number multipliers. Rust checks the value.
    "pattern": r"^[0-9.]+x(?![\s\S])",
}
PLAN_GATE_URGENCY_SCHEMA: dict[str, object] = {"type": "integer", "minimum": 0}
PLAN_GATE_NO_URGENCY_MESSAGE = (
    "This gate was created before urgency levels were supported. "
    "Keep the planner's level or create the gate again."
)
PLAN_GATE_INTEGER_CAPACITY_MESSAGE = (
    "This gate was created before <N>x capacity was supported. "
    "Use a whole number or create the gate again."
)


def plan_gate_optional_text(value: object) -> str | None:
    """Return *value* stripped, or ``None`` if it is blank or not a string."""
    return value.strip() or None if isinstance(value, str) else None


def plan_gate_optional_capacity(value: object) -> QueueCapacity | None:
    """Return a validated capacity budget, or ``None`` when omitted."""
    if value is None:
        return None
    from sase.macro.queue_directive import validate_queue_capacity_or_multiplier

    return validate_queue_capacity_or_multiplier(value)


def plan_gate_capacity_json(capacity: QueueCapacity) -> int | str:
    """Keep units numeric and write a multiplier in canonical queue syntax."""
    return capacity if isinstance(capacity, int) else str(capacity)


def read_plan_gate_capacity(value: object) -> QueueCapacity | None:
    """Recover a stored budget without coercing numeric strings or booleans."""
    if type(value) is int:
        return value
    if isinstance(value, str) and value.endswith("x"):
        try:
            return plan_gate_optional_capacity(value)
        except ValueError:
            pass
    return None


def read_plan_gate_urgency(value: object) -> int | None:
    """Recover a stored urgency level; anything else counts as none."""
    return value if type(value) is int and value >= 0 else None


def plan_gate_optional_weight(value: object) -> float | None:
    """Validate a JSON number with the same queue parser as the prompt."""
    if value is None:
        return None
    from sase.macro.queue_directive import validate_queue_weight

    if not isinstance(value, (int, float)):
        raise ValueError("Weight must be a non-negative finite number.")
    return validate_queue_weight(value)
