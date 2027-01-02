"""Choose the queue limit that a loaded row reports, and where it came from.

The full, compact, and filesystem loaders read the same two records in different
shapes. They all decide here, so a row cannot change its limit with its loader.
"""

from __future__ import annotations

from dataclasses import dataclass

from sase.core.runner_slots import agent_role_name
from sase.core.runner_slots.role_capacity import read_role_capacity

from ..agent import Agent


@dataclass(frozen=True, slots=True)
class RecordedLimit:
    """One record's limit, with the legacy spellings already resolved."""

    capacity: int | None = None
    explicit: bool = False
    multiplier: float | None = None


def valid_multiplier(value: object) -> float | None:
    """Return a stored multiplier that the shared queue rules accept."""
    from sase.macro.queue_directive import format_queue_capacity_multiplier

    if value is None or isinstance(value, bool):
        return None
    try:
        numeric = float(value)  # type: ignore[arg-type]
        formatted = format_queue_capacity_multiplier(numeric)
    except Exception:  # noqa: BLE001 - a bad record never costs the row.
        return None
    return numeric if formatted is not None else None


def apply_waiting_limit(
    agent: Agent,
    waiting: RecordedLimit,
    *,
    from_role: bool,
    role_capacity: object,
    agent_role: object,
    urgency_level: int | None = None,
) -> None:
    """Apply the limit that ``waiting.json`` quotes, even when it quotes none.

    An unflagged limit was typed, also when its number matches the role's. A
    limit from *urgency_level* is the last one that was worked out.
    """
    role = None
    if from_role and urgency_level is None:
        recorded = read_role_capacity(role_capacity)
        role = recorded.role if recorded is not None else agent_role_name(agent_role)
    agent.set_queue_capacity(
        waiting.capacity,
        explicit=waiting.explicit,
        multiplier=None if waiting.capacity is not None else waiting.multiplier,
        role=role,
        urgency_level=urgency_level,
        bounded=from_role,
    )


def apply_recorded_limit(
    agent: Agent,
    typed: RecordedLimit,
    *,
    role_capacity: object,
    at_slot_admission: bool,
) -> None:
    """Fill in the metadata's limit when the queue marker did not settle it.

    *at_slot_admission* says that a marker with a slot request was applied. The
    queue admits under that marker, so a limit it leaves out is gone: a role can
    lose its limit while its agent waits. Before that, and after the marker is
    removed, a typed limit counts first and then the one taken from the role.
    """
    if (
        at_slot_admission
        or agent.queue_capacity is not None
        or agent.queue_capacity_multiplier is not None
    ):
        return
    if typed.capacity is not None:
        agent.set_queue_capacity(typed.capacity, explicit=typed.explicit)
        return
    if typed.multiplier is not None:
        agent.set_queue_capacity(None, multiplier=typed.multiplier)
        return
    recorded = read_role_capacity(role_capacity)
    if recorded is not None:
        agent.set_queue_capacity(
            recorded.capacity,
            explicit=recorded.capacity is not None,
            multiplier=recorded.multiplier,
            role=recorded.role,
        )


__all__ = [
    "RecordedLimit",
    "apply_recorded_limit",
    "apply_waiting_limit",
    "valid_multiplier",
]
