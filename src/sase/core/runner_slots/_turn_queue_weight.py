"""Ask core which role, weight, claim and limits a turn starts with.

The precedence between an override, the prompt, a role line, a role setting and
the turn before is one Rust rule that :func:`resolve_turn_queue_weight` wraps.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ._queue_weight import (
    WORKER_ROLE,
    inheritable_queue_weight,
    project_roles,
    recorded_agent_role,
)


@dataclass(frozen=True)
class TurnQueueWeight:
    """A turn's claim decision, and its role's current capacity and priority.

    A source of ``role_line`` means that a ``%queue(..., role=...)`` line set the
    value, which is then as typed as one in the turn's own prompt. A capacity
    from ``urgency`` has no number here: each queue check works it out from
    ``urgency_level``.
    """

    weight: float
    explicit: bool
    source: str
    role: str
    starts_role: bool
    acquires_claim: bool
    capacity: int | None
    capacity_multiplier: float | None
    description: str | None
    capacity_source: str | None = None
    priority: int | None = None
    priority_source: str | None = None
    urgency_level: int | None = None


def resolve_turn_queue_weight(
    *,
    predecessor: Mapping[str, Any] | None,
    turn_role: str | None,
    project: str | None = None,
    prompt_weight: float | None = None,
    panel_weight: float | None = None,
    same_process: bool = False,
    queue_roles: Mapping[str, Any] | None = None,
    borrowed_role: bool = False,
    urgency: Mapping[str, Any] | None = None,
) -> TurnQueueWeight:
    """Ask core to choose the role, weight and claim for this turn.

    *queue_roles* is what this turn records for its session's roles. A turn with
    a *borrowed_role* asked for it, and no role setting limits that turn.
    *urgency* is the level that the turn saved and this machine's table, from
    :func:`~sase.core.runner_slots.urgency.turn_urgency`.
    """
    from sase.core.rust import require_rust_binding
    from sase.plan_chain import agent_session_role_value

    from .role_grant import without_role_grant

    request: dict[str, Any] = {
        "panel_weight": panel_weight,
        "prompt_weight": prompt_weight,
        "turn_role": turn_role,
        "roles": project_roles(project),
        "same_process": same_process,
    }
    # A core from before role lines refuses both keys.
    if queue_roles:
        request["queue_roles"] = dict(queue_roles)
    if borrowed_role:
        request["borrowed_role"] = True
    if urgency is not None:
        request["urgency"] = dict(urgency)
    if predecessor is not None:
        predecessor = without_role_grant(predecessor)
        weight, explicit = inheritable_queue_weight(predecessor)
        previous_role = recorded_agent_role(predecessor)
        if previous_role is None and agent_session_role_value(predecessor) == "code":
            previous_role = WORKER_ROLE
        request["predecessor"] = {
            "weight": weight,
            "weight_explicit": explicit
            or predecessor.get("queue_weight_explicit") is True,
            "agent_role": previous_role,
        }
    resolved = require_rust_binding("resolve_turn_queue_weight")(request)
    return TurnQueueWeight(
        weight=float(resolved["weight"]),
        explicit=resolved["explicit"] is True,
        source=str(resolved["source"]),
        role=resolved["agent_role"],
        starts_role=resolved["starts_role"] is True,
        acquires_claim=resolved["claim_action"] == "acquire",
        capacity=resolved.get("capacity"),
        capacity_multiplier=resolved.get("capacity_multiplier"),
        description=resolved.get("description"),
        capacity_source=resolved.get("capacity_source"),
        priority=resolved.get("priority"),
        priority_source=resolved.get("priority_source"),
        urgency_level=resolved.get("urgency_level"),
    )
