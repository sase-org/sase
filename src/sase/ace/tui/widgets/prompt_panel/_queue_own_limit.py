"""Word an agent's own queue limit, and how a share of the machine limit is worked out.

The ``Queue:`` field writes a share's number as the row does (``24*``) and says once
where it comes from: ``24* = 0.75x of the machine limit 32``.

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from rich.text import Text

from sase.core.runner_slots import DEFAULT_QUEUE_WEIGHT

from ...models._queue_budget import authored_queue_budget
from ...models.agent import Agent
from ...models.agent_runner_slots import format_scaled_capacity
from .._queue_weight_badge import queue_capacity_badge_number_style
from ._queue_reason import (
    QUEUE_DIM_STYLE,
    QUEUE_WORD_STYLE,
    QueueReasonFacts,
    QueueShare,
    format_amount,
    limit_number_style,
    queue_share,
)


def row_limit_facts(
    row: Agent,
    *,
    machine_limit: float | None,
    remote: bool,
    role_fields: Mapping[str, Any] | None = None,
) -> QueueReasonFacts:
    """Return what *row*'s own fields say about its weight and its limit."""
    capacity, multiplier = authored_queue_budget(row)
    if capacity is None and multiplier is None and role_fields is not None:
        capacity = role_fields.get("queue_capacity")
        multiplier = role_fields.get("queue_capacity_multiplier")
    if row.queue_weight_invalid:
        weight = None
    else:
        weight = DEFAULT_QUEUE_WEIGHT if row.queue_weight is None else row.queue_weight
    return QueueReasonFacts(
        weight=weight,
        weight_explicit=row.queue_weight_explicit,
        limit=_row_admission_limit(
            row, capacity, multiplier, weight, machine_limit, remote=remote
        ),
        own_limit=capacity is not None or multiplier is not None,
        machine_limit=machine_limit,
        capacity=capacity,
        share=queue_share(multiplier, machine_limit),
    )


def _row_admission_limit(
    row: Agent,
    capacity: int | None,
    multiplier: float | None,
    weight: float | None,
    machine_limit: float | None,
    *,
    remote: bool,
) -> float | None:
    """Return the units that *row*'s own limit comes to at admission.

    The waiter's own admission snapshot wins. Without one, the shared Rust rule
    applies the machine limit and lifts the budget to the agent's weight.
    """
    if multiplier is not None and (remote or weight is None):
        return None
    if row.runner_admission_limit is not None:
        return row.runner_admission_limit
    if weight is None or (capacity is None and multiplier is None):
        return None
    from sase.macro.queue_directive import queue_admission_limit

    return queue_admission_limit(
        capacity=capacity,
        explicit=capacity is not None,
        multiplier=multiplier,
        weight=weight,
        effective_limit=machine_limit,
    )


def share_equation(label: str, units: float, style: str) -> Text:
    """Return ``24* = 0.75x``, with the number as the row draws it."""
    text = Text(style=QUEUE_WORD_STYLE)
    text.append(format_scaled_capacity(units), style=style)
    text.append(f" = {label}")
    return text


def machine_limit_words(machine_limit: float | None, remote: str | None = None) -> str:
    """Name the limit that a share is taken of, with its value when it is known."""
    if machine_limit is not None:
        return f"the machine limit {format_amount(machine_limit)}"
    return "the machine limit" if remote is None else f"{remote}'s machine limit"


def share_explanation(
    facts: QueueReasonFacts, share: QueueShare, *, remote: str | None, stated: bool
) -> Text:
    """Return the line that explains the own limit in a queued agent's sentence.

    *stated* says whether that sentence already names an amount for the own limit.
    """
    if share.units is None:
        return _unknown_share("share" if stated else "own limit", share, remote)
    text = share_equation(share.label, share.units, share.number_style)
    text.append(f" of {machine_limit_words(facts.machine_limit)}")
    if facts.limit is not None and facts.raises_share:
        text.append(" · ", style=QUEUE_DIM_STYLE)
        text.append(f"raised to {format_amount(facts.limit)} to fit its weight")
    return text


def own_limit_text(
    facts: QueueReasonFacts, *, remote: str | None, finished: bool = False
) -> Text | None:
    """Return the own limit as one part of the field, or ``None`` without one."""
    if facts.share is not None:
        return _share_text(facts, facts.share, remote=remote, finished=finished)
    capacity = facts.capacity
    if capacity is None:
        return None
    style = queue_capacity_badge_number_style(
        capacity,
        explicit=True,
        effective_limit=None if finished else facts.machine_limit,
    )
    text = Text("own limit ", style=QUEUE_WORD_STYLE)
    if not finished and facts.limit is not None and facts.limit > capacity > 0:
        text.append(format_amount(facts.limit), style=style)
        text.append(f", raised from {capacity} to fit its weight")
        return text
    text.append(str(capacity), style=style)
    if capacity == 0 and not finished:
        text.append(", so it starts only when nothing is in use")
    return text


def _share_text(
    facts: QueueReasonFacts,
    share: QueueShare,
    *,
    remote: str | None,
    finished: bool,
) -> Text:
    if finished:
        # Nothing recorded the limit it ran under, so name today's as today's.
        text = _unknown_share("own limit", share, remote)
        if share.units is not None and facts.machine_limit is not None:
            text.append(" (")
            text.append(format_scaled_capacity(share.units), style=share.number_style)
            text.append(
                f" at the current limit of {format_amount(facts.machine_limit)})"
            )
        return text
    if share.units is None:
        if facts.limit is None:
            return _unknown_share("own limit", share, remote)
        text = Text("own limit ", style=QUEUE_WORD_STYLE)
        text.append(format_amount(facts.limit), style=share.number_style)
        text.append(" · ", style=QUEUE_DIM_STYLE)
        text.append_text(_unknown_share("share", share, remote))
        return text
    text = Text("own limit ", style=QUEUE_WORD_STYLE)
    if facts.limit is not None and facts.raises_share:
        text.append(
            format_amount(facts.limit),
            style=limit_number_style(facts.limit, facts.machine_limit),
        )
        text.append(", raised from ")
        text.append(format_scaled_capacity(share.units), style=share.number_style)
        text.append(" to fit its weight")
        text.append(" · ", style=QUEUE_DIM_STYLE)
    text.append_text(share_equation(share.label, share.units, share.number_style))
    text.append(f" of {machine_limit_words(facts.machine_limit)}")
    return text


def _unknown_share(words: str, share: QueueShare, remote: str | None) -> Text:
    text = Text(f"{words} ", style=QUEUE_WORD_STYLE)
    text.append(share.label, style=share.number_style)
    text.append(f" of {machine_limit_words(None, remote)}")
    return text
