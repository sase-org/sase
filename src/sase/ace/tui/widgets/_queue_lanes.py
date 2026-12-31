"""Draw the queued-agent count split by queue budget (``2 c8, 1 c7, 3 c6, 2 c5``).

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

import math
from collections.abc import Iterable

from rich.text import Text

from sase.core.runner_slots import CapacityQueueLane

from ..agent_count_chip import AGENT_COUNT_CHIP_QUEUED_STYLE
from ..models.agent_runner_slots import format_capacity_value
from ._queue_weight_badge import QueueBudgetBadge

# Budgets named before the rest pool into ``N c*``: with room, and without.
QUEUE_LANES_NAMED = 3
QUEUE_LANES_FOLDED = 0

_POOLED_LABEL = "*"


def fold_queue_lanes(
    lanes: Iterable[CapacityQueueLane], *, named: int
) -> tuple[CapacityQueueLane, ...]:
    """Return the authored lanes, pooling all but the first *named* into ``*``.

    A pool always holds at least two budgets, so one leftover keeps its label.
    """
    authored = tuple(lane for lane in lanes if lane.label is not None)
    pooled = authored[named:]
    if len(pooled) < 2:
        return authored
    return (
        *authored[:named],
        CapacityQueueLane(
            _POOLED_LABEL,
            sum(lane.count for lane in pooled),
            any(lane.over_limit for lane in pooled),
        ),
    )


def _header_explicit_lane(lane: CapacityQueueLane) -> CapacityQueueLane:
    """Convert a resolved multiplier lane to its whole-unit header budget."""
    if (
        lane.units is None
        or lane.limit is None
        or not math.isfinite(lane.units)
        or not math.isfinite(lane.limit)
        or lane.limit <= 0.0
    ):
        return lane
    whole = max(1, math.floor(lane.units))
    return CapacityQueueLane(str(whole), lane.count, whole > lane.limit)


def _merge_explicit_lanes(
    lanes: Iterable[CapacityQueueLane],
) -> list[CapacityQueueLane]:
    """Merge explicit lanes that draw the same label, keeping first position."""
    merged: list[CapacityQueueLane] = []
    positions: dict[str, int] = {}
    for raw in lanes:
        lane = _header_explicit_lane(raw)
        label = lane.label
        if label is None:
            continue
        index = positions.get(label)
        if index is None:
            positions[label] = len(merged)
            merged.append(lane)
        else:
            existing = merged[index]
            merged[index] = CapacityQueueLane(
                label,
                existing.count + lane.count,
                existing.over_limit or lane.over_limit,
            )
    return merged


def _header_queue_lanes(
    lanes: Iterable[CapacityQueueLane], *, named: int
) -> tuple[CapacityQueueLane, ...]:
    """Return header lanes, converting multipliers and leading with the limit."""
    default_count = 0
    default_limit: float | None = None
    explicit: list[CapacityQueueLane] = []
    for lane in lanes:
        if lane.label is None:
            default_count += lane.count
            if lane.limit is not None and default_limit is None:
                default_limit = lane.limit
        else:
            explicit.append(lane)
    merged = _merge_explicit_lanes(explicit)
    if (
        default_count == 0
        or default_limit is None
        or not math.isfinite(default_limit)
        or default_limit <= 0.0
    ):
        return fold_queue_lanes(merged, named=named)
    machine_label = format_capacity_value(default_limit, minimum_decimal=False)
    machine_count = default_count
    remaining: list[CapacityQueueLane] = []
    for lane in merged:
        if lane.label == machine_label:
            machine_count += lane.count
        else:
            remaining.append(lane)
    return (
        CapacityQueueLane(machine_label, machine_count),
        *fold_queue_lanes(remaining, named=named),
    )


def queue_breakdown_text(lanes: Iterable[CapacityQueueLane], *, named: int) -> Text:
    """Return the header's `` (2 c8, 1 c7, 3 c6, 2 c5)`` for *lanes*."""
    # A style on ``Text`` itself would dim the counts and budgets as well.
    text = Text()
    text.append(" (", style="dim")
    append_queue_lanes(text, _header_queue_lanes(lanes, named=named))
    text.append(")", style="dim")
    return text


def append_queue_lanes(
    text: Text,
    lanes: Iterable[CapacityQueueLane],
) -> None:
    """Append ``3 c6, 2 c5``, drawing any unlabelled lane as ``N default``."""
    for index, lane in enumerate(lanes):
        if index:
            text.append(", ", style="dim")
        text.append(str(lane.count), style=AGENT_COUNT_CHIP_QUEUED_STYLE)
        if lane.label is None:
            text.append(" default", style="dim")
        else:
            QueueBudgetBadge(lane.label, lane.over_limit, lane.units).append_to(text)
