"""The CLAN card's ``Queue:`` field.

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

from datetime import datetime

from rich.text import Text

from sase.agent.status_buckets import QUEUED_STATUS, agent_status_bucket

from ...models._multiplier_budget import format_budget_units
from ...models.agent import Agent
from .._clan_queue_budget import clan_queue_budget
from ._agent_queue_field import (
    QUEUE_WORD_STYLE,
    ResponsiveQueueSection,
    holding_text,
    join_queue_parts,
    queued_place,
)
from ._queue_reason import QUEUE_DIM_STYLE, usable_limit


def build_clan_queue_section(
    agent: Agent, *, now: datetime | None = None
) -> ResponsiveQueueSection | None:
    """Return the clan's lone waiter, summed charge, and member limits."""
    lines: list[Text] = []
    if agent.status == QUEUED_STATUS and agent.wait_display_source is not None:
        # Two waiters have two ranks, so the clan only mirrors a lone one.
        queued = queued_place(agent, now=now)
        parts = [queued.line]
        if queued.reason is not None:
            parts.append(Text(queued.reason.short, style=queued.reason.short_style))
        lines.append(join_queue_parts(parts))
    units = [
        part for part in (_clan_charge(agent), _clan_limits(agent)) if part is not None
    ]
    if units:
        lines.append(join_queue_parts(units))
    return ResponsiveQueueSection(tuple(lines)) if lines else None


def _clan_charge(agent: Agent) -> Text | None:
    if (
        agent.fleet_origin_alias
        or agent.capacity_state != "holding"
        or agent.capacity_charged is None
        or agent_status_bucket(agent) in {"Done", "Failed"}
    ):
        return None
    return holding_text(
        agent.capacity_charged, usable_limit(agent.runner_effective_limit)
    )


def _clan_limits(agent: Agent) -> Text | None:
    """Return the limit each counted member has, or a breakdown when they differ."""
    budget = clan_queue_budget(agent)
    badge = budget.badge
    if badge is None:
        return None
    if badge.label == "*":
        text = Text("own limits vary: ", style=QUEUE_WORD_STYLE)
        for index, (label, count) in enumerate(budget.counts):
            if index:
                text.append(" · ", style=QUEUE_DIM_STYLE)
            if label is None:
                text.append("not set")
            else:
                text.append(
                    format_budget_units(label, budget.units_for(label)),
                    style=badge.number_style,
                )
            text.append(f" ×{count}")
    else:
        text = Text("own limit ", style=QUEUE_WORD_STYLE)
        text.append(
            format_budget_units(badge.label, badge.units), style=badge.number_style
        )
        if not badge.label.isdecimal() and badge.units is None:
            text.append(" of the machine limit")
        text.append(" per member")
    if budget.unfinished_only:
        text.append(" (unfinished only)", style=QUEUE_DIM_STYLE)
    return text
