"""Format an authored ``<M>x`` budget with the units it comes to (``0.6x=12``).

Import this at the point of use: only a multiplier needs it, not the first paint.
"""

from __future__ import annotations

from sase.macro.queue_directive import format_queue_capacity_multiplier
from sase.macro.queue_units import queue_multiplier_units

from ._agent_runner_slot_types import format_capacity_value


def format_budget_units(label: str, units: float | None) -> str:
    """Return ``0.6x=12``, or just *label* when its units are unknown."""
    if units is None:
        return label
    return f"{label}={format_capacity_value(units, minimum_decimal=False)}"


def format_multiplier_budget(multiplier: object, effective_limit: object) -> str | None:
    """Return a multiplier with its units (``0.6x=12``), or ``None`` if invalid."""
    if multiplier is None:
        return None
    label = format_queue_capacity_multiplier(multiplier)
    if label is None:
        return None
    return format_budget_units(
        label, queue_multiplier_units(multiplier, effective_limit)
    )
