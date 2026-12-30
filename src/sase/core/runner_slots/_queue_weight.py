"""Shared queue-weight validation, role weights, and turn-weight resolution.

Explicit ``0.0`` is a valid non-occupying weight. Implicit zero stays
invalid, matching the Rust record/marker/fleet helpers. The precedence between
an override, the prompt, a role weight, and the turn before is one Rust rule
that :func:`resolve_turn_queue_weight` wraps.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

QUEUE_WEIGHT_ERROR = (
    "queue_weight must be a non-negative finite number; "
    "0 is valid only when queue_weight_explicit is true"
)
MONITOR_QUEUE_WEIGHT_OVERRIDDEN_KEY = "monitor_queue_weight_overridden"
MONITOR_INHERITED_QUEUE_WEIGHT_KEY = "monitor_inherited_queue_weight"
MONITOR_INHERITED_QUEUE_WEIGHT_EXPLICIT_KEY = "monitor_inherited_queue_weight_explicit"

# The role that gave this session its weight. Every later turn carries it.
QUEUE_WEIGHT_ROLE_KEY = "queue_weight_role"
# The role that this turn started without any weight for it. Admission reads the
# setting once more for such a turn.
QUEUE_WEIGHT_ROLE_CANDIDATE_KEY = "queue_weight_role_candidate"

CODER_WEIGHT_ROLE = "coder"
EPIC_PHASE_WEIGHT_ROLE = "epic_phase"
EPIC_LAND_WEIGHT_ROLE = "epic_land"
QUEUE_WEIGHT_ROLES = (
    CODER_WEIGHT_ROLE,
    EPIC_PHASE_WEIGHT_ROLE,
    EPIC_LAND_WEIGHT_ROLE,
)


def valid_queue_weight(value: object, *, explicit: bool) -> float | None:
    """Return a finite queue weight, accepting ``0.0`` only when *explicit*."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    weight = float(value)
    if not math.isfinite(weight):
        return None
    if weight == 0.0:
        return 0.0 if explicit else None
    if weight < 0.0:
        return None
    return weight


def inheritable_queue_weight(meta: Mapping[str, Any]) -> tuple[float | None, bool]:
    """Return the weight and explicitness a successor should inherit.

    User-authored explicit ``0.0`` stays ``(0.0, True)``. A positive weight
    is inherited implicitly so lineage claim reuse still works. A host
    ``queue_weight_override`` (the epic-launch monitor's quiet zero) is not
    inherited: successors receive the pre-override values, or ``(None, False)``
    when the starter had no weight.
    """
    if meta.get(MONITOR_QUEUE_WEIGHT_OVERRIDDEN_KEY) is True:
        if MONITOR_INHERITED_QUEUE_WEIGHT_KEY not in meta:
            return None, False
        return _inheritable_from_stored(
            meta.get(MONITOR_INHERITED_QUEUE_WEIGHT_KEY),
            meta.get(MONITOR_INHERITED_QUEUE_WEIGHT_EXPLICIT_KEY) is True,
        )
    if meta.get("queue_weight_invalid") is True:
        return None, False
    if "queue_weight" not in meta:
        return None, False
    return _inheritable_from_stored(
        meta.get("queue_weight"),
        meta.get("queue_weight_explicit") is True,
    )


def _inheritable_from_stored(
    value: object, explicit: bool
) -> tuple[float | None, bool]:
    weight = valid_queue_weight(value, explicit=explicit)
    if weight is None:
        return None, False
    if weight == 0.0:
        return 0.0, True
    return weight, False


def queue_role_weights() -> dict[str, float]:
    """Return the configured ``queue.role_weights``, without the unset roles.

    ``null`` means "no role weight". Anything that is not a positive finite
    number is ignored with a warning.
    """
    try:
        from sase.config import load_merged_config

        merged: object = load_merged_config()
    except Exception:
        return {}
    queue = merged.get("queue") if isinstance(merged, dict) else None
    configured = queue.get("role_weights") if isinstance(queue, dict) else None
    if not isinstance(configured, dict):
        return {}
    weights: dict[str, float] = {}
    for role in QUEUE_WEIGHT_ROLES:
        raw = configured.get(role)
        if raw is None:
            continue
        weight = valid_queue_weight(raw, explicit=False)
        if weight is None:
            log.warning(
                "queue.role_weights.%s: ignoring %r (expected a positive number)",
                role,
                raw,
            )
            continue
        weights[role] = weight
    return weights


def queue_weight_role(value: object) -> str | None:
    """Return *value* when it names a role that can have a weight."""
    return value if isinstance(value, str) and value in QUEUE_WEIGHT_ROLES else None


@dataclass(frozen=True)
class TurnQueueWeight:
    """One turn's resolved weight and what it does with the claim before it."""

    weight: float
    explicit: bool
    source: str
    role: str | None
    starts_role: bool
    acquires_claim: bool


def resolve_turn_queue_weight(
    *,
    predecessor: Mapping[str, Any] | None,
    turn_role: str | None,
    prompt_weight: float | None = None,
    panel_weight: float | None = None,
    same_process: bool = False,
) -> TurnQueueWeight:
    """Resolve one turn's weight through the shared Rust precedence rule.

    *predecessor* is the ``agent_meta.json`` of the turn before, or ``None`` for
    a launch that continues nothing. A monitor's temporary zero never reaches
    the rule, because :func:`inheritable_queue_weight` reads past it.
    """
    from sase.core.rust import require_rust_binding

    request: dict[str, Any] = {
        "panel_weight": panel_weight,
        "prompt_weight": prompt_weight,
        "turn_role": turn_role,
        "role_weights": queue_role_weights() if turn_role else {},
        "same_process": same_process,
    }
    if predecessor is not None:
        weight, explicit = inheritable_queue_weight(predecessor)
        request["predecessor"] = {
            "weight": weight,
            "weight_explicit": explicit,
            "queue_weight_role": queue_weight_role(
                predecessor.get(QUEUE_WEIGHT_ROLE_KEY)
            ),
            "is_coder": _is_coder_turn(predecessor),
        }
    resolved = require_rust_binding("resolve_turn_queue_weight")(request)
    return TurnQueueWeight(
        weight=float(resolved["weight"]),
        explicit=resolved["explicit"] is True,
        source=str(resolved["source"]),
        role=resolved.get("queue_weight_role"),
        starts_role=resolved["starts_role"] is True,
        acquires_claim=resolved["claim_action"] == "acquire",
    )


def _is_coder_turn(meta: Mapping[str, Any]) -> bool:
    from sase.plan_chain import agent_session_role_value

    return (
        agent_session_role_value(meta) == "code"
        or meta.get(QUEUE_WEIGHT_ROLE_CANDIDATE_KEY) == CODER_WEIGHT_ROLE
    )
