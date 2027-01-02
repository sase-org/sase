"""The CLAN card's ``Queue:`` field.

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

from datetime import datetime

from rich.text import Text

from sase.agent.status_buckets import QUEUED_STATUS, agent_status_bucket

from ...models._queue_budget import usable_limit
from ...models.agent import Agent
from ...models.agent_runner_slots import format_scaled_capacity
from .._clan_queue_budget import ClanQueueBudget, clan_queue_budget
from .._queue_weight_badge import budget_label_is_level, budget_label_is_share
from ._agent_queue_field import (
    ResponsiveQueueSection,
    holding_text,
    join_queue_parts,
    queued_place,
)
from ._queue_own_limit import machine_limit_words, share_equation
from ._queue_reason import QUEUE_DIM_STYLE, QUEUE_WORD_STYLE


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
    budget = clan_queue_budget(agent)
    units = [
        part for part in (_clan_charge(agent), _clan_limits(budget)) if part is not None
    ]
    if units:
        lines.append(join_queue_parts(units))
    shares = _clan_share_explanation(budget)
    if shares is not None:
        lines.append(shares)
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


def _clan_limits(budget: ClanQueueBudget) -> Text | None:
    """Return the limit each counted member has, or a breakdown when they differ."""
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
                _append_limit(text, budget, label, badge.number_style)
            text.append(f" ×{count}")
    else:
        level = budget_label_is_level(badge.label)
        text = Text("urgency " if level else "own limit ", style=QUEUE_WORD_STYLE)
        _append_limit(text, budget, badge.label, badge.number_style)
        text.append(" per member")
    if budget.unfinished_only:
        text.append(" (unfinished only)", style=QUEUE_DIM_STYLE)
    return text


def _append_limit(text: Text, budget: ClanQueueBudget, label: str, style: str) -> None:
    """Append ``12*`` for a known share, the share in words, or a plain ``5``."""
    share = budget.share_for(label)
    if share is not None:
        text.append(format_scaled_capacity(share[1]), style=style)
        return
    text.append(label, style=style)
    if budget_label_is_share(label):
        text.append(f" of {machine_limit_words(None)}")


def _clan_share_explanation(budget: ClanQueueBudget) -> Text | None:
    """Return ``12* = 0.6x · 5* = 0.25x of the machine limit 20``.

    The equations follow the order of the counts. The machine limit is named once
    when they all use the same one.
    """
    badge = budget.badge
    known = [
        (label, share)
        for label, _count in budget.counts
        if label is not None and (share := budget.share_for(label)) is not None
    ]
    if badge is None or not known:
        return None
    shared = len({limit for _label, (limit, _units) in known}) == 1
    parts: list[Text] = []
    for index, (label, (limit, units)) in enumerate(known):
        part = share_equation(label, units, badge.number_style)
        if not shared or index == len(known) - 1:
            part.append(f" of {machine_limit_words(limit)}")
        parts.append(part)
    return join_queue_parts(parts)
