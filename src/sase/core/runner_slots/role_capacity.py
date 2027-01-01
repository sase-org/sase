"""The ``role_capacity`` record: the queue limit that a turn took from its role.

A role's limit lives in config, which can change while the turn runs, and the
queue marker that quotes it is gone once the turn starts. This record keeps the
setting that the turn was admitted under. It has its own key because the
``queue_capacity*`` keys of ``agent_meta.json`` mean that someone typed the
limit, and a monitor's follow-up repeats those in its prompt.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sase.plan_chain import TURN_KIND_KEY, agent_session_role_value

from ._queue_weight import agent_role_name
from ._turn_queue_weight import TurnQueueWeight
from .role_grant import queued_role_grant

ROLE_CAPACITY_KEY = "role_capacity"

#: The metadata keys of a limit that someone typed, old spellings included.
TYPED_CAPACITY_KEYS = (
    "queue_capacity",
    "queue_capacity_explicit",
    "queue_capacity_multiplier",
    "wait_runners",
    "wait_runners_explicit",
)

_COMMAND_TURNS = frozenset({"gate", "monitor"})


@dataclass(frozen=True)
class _RoleCapacity:
    """A usable record. Exactly one of the two limits is set."""

    role: str
    capacity: int | None = None
    multiplier: float | None = None


def new_role_capacity(resolved: TurnQueueWeight) -> dict[str, Any] | None:
    """Return the record for *resolved*, or ``None`` when its role sets no limit.

    A limit from a ``%queue(..., role=...)`` line counts as typed, and the turn's
    ``queue_roles`` record already holds it.
    """
    if resolved.capacity_source == "role_line":
        return None
    if resolved.capacity is not None:
        return {"role": resolved.role, "queue_capacity": resolved.capacity}
    if resolved.capacity_multiplier is not None:
        return {
            "role": resolved.role,
            "queue_capacity_multiplier": resolved.capacity_multiplier,
        }
    return None


def read_role_capacity(value: object) -> _RoleCapacity | None:
    """Return the usable record in a stored ``role_capacity`` *value*."""
    from sase.macro.queue_directive import resolve_authored_queue_capacity_multiplier

    if not isinstance(value, Mapping):
        return None
    role = agent_role_name(value.get("role"))
    if role is None:
        return None
    if "queue_capacity" in value:
        capacity = value["queue_capacity"]
        if type(capacity) is int and capacity > 0:
            return _RoleCapacity(role, capacity=capacity)
        return None
    multiplier = resolve_authored_queue_capacity_multiplier(value)
    return None if multiplier is None else _RoleCapacity(role, multiplier=multiplier)


def takes_role_capacity(meta: Mapping[str, Any]) -> bool:
    """Return whether the turn that *meta* describes runs under its role's limit.

    A gate and a monitor only carry the role along for the turn after them, and
    a role that a light agent asked for may use the whole machine.
    """
    return (
        agent_session_role_value(meta) not in _COMMAND_TURNS
        and meta.get(TURN_KIND_KEY) not in _COMMAND_TURNS
        and queued_role_grant(meta) is None
    )


def typed_capacity_fields(
    capacity: int | None, multiplier: float | None
) -> dict[str, Any]:
    """Return the metadata fields of a typed limit, or none when there is none."""
    if capacity is not None:
        return {"queue_capacity": capacity, "queue_capacity_explicit": True}
    if multiplier is not None:
        return {"queue_capacity_multiplier": multiplier}
    return {}


def has_typed_capacity(meta: Mapping[str, Any]) -> bool:
    """Return whether *meta* records a limit that someone typed."""
    return any(
        meta.get(key) is not None
        for key in ("queue_capacity", "queue_capacity_multiplier", "wait_runners")
    )


__all__ = [
    "ROLE_CAPACITY_KEY",
    "TYPED_CAPACITY_KEYS",
    "has_typed_capacity",
    "new_role_capacity",
    "read_role_capacity",
    "takes_role_capacity",
    "typed_capacity_fields",
]
