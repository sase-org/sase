"""Group capacity waiters by the budget each one was launched with."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

_LEGACY_ZERO_LABEL = "0"


@dataclass(frozen=True, slots=True)
class CapacityQueueLane:
    """Waiters sharing one budget label, or ``None`` for the machine default.

    ``label`` is the budget as it was written (``5``, ``0.6x``, ``5/8``). The agent-row
    badge shows an integer as it is and a multiplier as its ``units``. ``over_limit``
    marks a budget the row badge draws in gold. ``limit`` carries the positive
    effective machine limit on the default and multiplier lanes and is ``None`` on
    integer lanes. ``units`` is what a multiplier lane comes to at that limit,
    before admission raises it to a waiter's weight.
    """

    label: str | None
    count: int
    over_limit: bool = False
    limit: float | None = None
    units: float | None = None


def capacity_queue_lanes(
    waiters: Iterable[Mapping[str, Any]],
    *,
    effective_limit: float,
) -> tuple[CapacityQueueLane, ...]:
    """Return default waiters first, then authored budgets, highest first.

    The counts always add up to the number of *waiters*. A legacy ``c0`` drain
    waiter is admitted at its own weight, so that lane has no single limit and
    sorts last.
    """
    counts: dict[str | None, int] = {}
    over_limits: dict[str | None, bool] = {}
    admission_limits: dict[str | None, float] = {}
    lane_units: dict[str | None, float | None] = {}
    for waiter in waiters:
        label, over_limit, units = _authored_budget(waiter, effective_limit)
        counts[label] = counts.get(label, 0) + 1
        over_limits[label] = over_limits.get(label, False) or over_limit
        lane_units[label] = units
        admission_limits[label] = max(
            admission_limits.get(label, 0.0),
            _finite(waiter.get("admission_limit")),
        )
    labels = sorted(
        counts,
        key=lambda label: (
            label is not None,
            label == _LEGACY_ZERO_LABEL,
            -admission_limits[label],
            label or "",
        ),
    )
    resolved_limit = _finite(effective_limit)
    lane_limit = resolved_limit if resolved_limit > 0.0 else None
    return tuple(
        CapacityQueueLane(
            label,
            counts[label],
            over_limits[label],
            lane_limit if label is None or lane_units[label] is not None else None,
            lane_units[label],
        )
        for label in labels
    )


def _authored_budget(
    waiter: Mapping[str, Any], effective_limit: float
) -> tuple[str | None, bool, float | None]:
    """Return one waiter's badge label, whether it is gold, and multiplier units."""
    if waiter.get("queue_capacity_explicit") is not True:
        return None, False, None
    # Threshold restoration can add an implicit integer beside a multiplier, so
    # a multiplier always names the authored budget.
    multiplier = waiter.get("queue_capacity_multiplier")
    if multiplier is not None:
        from sase.macro.queue_directive import format_queue_capacity_multiplier
        from sase.macro.queue_units import queue_multiplier_units

        label = format_queue_capacity_multiplier(multiplier)
        return (
            label,
            label is not None and _finite(multiplier) > 1.0,
            queue_multiplier_units(multiplier, effective_limit),
        )
    capacity = waiter.get("queue_capacity")
    if capacity is None:
        capacity = waiter.get("wait_runners")
    if type(capacity) is not int:
        return None, False, None
    return str(capacity), capacity > effective_limit, None


def _finite(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    number = float(value)
    return number if math.isfinite(number) else 0.0


__all__ = ["CapacityQueueLane", "capacity_queue_lanes"]
