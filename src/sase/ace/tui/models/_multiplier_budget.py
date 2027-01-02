"""Format the queue budget a member list shows, such as ``c5`` or ``c12*``.

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

from sase.macro.queue_units import queue_multiplier_units

from ._agent_runner_slot_types import format_scaled_capacity
from ._queue_budget import queue_machine_limit, role_limit_is_over, row_queue_budget
from ._row_urgency import level_in_place_of_limit
from .agent import Agent


def member_list_budget(row: Agent) -> str | None:
    """Return *row*'s budget as its own row would draw it, or ``None`` without one."""
    level = level_in_place_of_limit(row)
    limit = None if row.queue_capacity_urgency is not None else _limit_text(row)
    if level is None:
        return limit
    return f"U{level}" if limit is None else f"U{level} {limit}"


def _limit_text(row: Agent) -> str | None:
    capacity, multiplier = row_queue_budget(row)
    if multiplier is not None:
        units = queue_multiplier_units(multiplier, queue_machine_limit(row))
        return f"c{format_scaled_capacity(units)}"
    if capacity is None and not role_limit_is_over(row):
        # An implicit zero is the queue marker's way to say that no limit is set.
        capacity = row.wait_runners or None
    return None if capacity is None else f"c{capacity}"
