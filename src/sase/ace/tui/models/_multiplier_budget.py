"""Format the queue budget a member list shows, such as ``c5`` or ``c12*``.

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

from sase.macro.queue_units import queue_multiplier_units

from ._agent_runner_slot_types import format_scaled_capacity
from ._queue_budget import authored_queue_budget, queue_machine_limit
from .agent import Agent


def member_list_budget(row: Agent) -> str | None:
    """Return *row*'s budget as its own row would draw it, or ``None`` without one."""
    capacity, multiplier = authored_queue_budget(row)
    if multiplier is not None:
        units = queue_multiplier_units(multiplier, queue_machine_limit(row))
        return f"c{format_scaled_capacity(units)}"
    if capacity is None:
        capacity = row.wait_runners
    return None if capacity is None else f"c{capacity}"
