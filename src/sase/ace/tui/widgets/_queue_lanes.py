"""Draw the queued-agent count split by queue budget (``3 c6, 2 c5``).

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

from collections.abc import Iterable

from rich.text import Text

from sase.core.runner_slots import CapacityQueueLane

from ..agent_count_chip import AGENT_COUNT_CHIP_QUEUED_STYLE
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


def queue_breakdown_text(lanes: Iterable[CapacityQueueLane], *, named: int) -> Text:
    """Return the header's `` (3 c6, 2 c5)`` for *lanes*."""
    # A style on ``Text`` itself would dim the counts and budgets as well.
    text = Text()
    text.append(" (", style="dim")
    append_queue_lanes(text, fold_queue_lanes(lanes, named=named))
    text.append(")", style="dim")
    return text


def append_queue_lanes(
    text: Text,
    lanes: Iterable[CapacityQueueLane],
    *,
    include_default: bool = False,
) -> None:
    """Append ``3 c6, 2 c5``, plus ``N default`` when *include_default* is set."""
    shown = [lane for lane in lanes if include_default or lane.label is not None]
    for index, lane in enumerate(shown):
        if index:
            text.append(", ", style="dim")
        text.append(str(lane.count), style=AGENT_COUNT_CHIP_QUEUED_STYLE)
        if lane.label is None:
            text.append(" default", style="dim")
        else:
            QueueBudgetBadge(lane.label, lane.over_limit).append_to(text)
