"""Word an agent's own queue limit, and how a share of the machine limit is worked out.

The ``Queue:`` field writes a share's number as the row does (``24*``) and says once
where it comes from: ``24* = 0.75x of the machine limit 32``.

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

from rich.text import Text

from sase.core.runner_slots import DEFAULT_QUEUE_WEIGHT
from sase.core.runner_slots.urgency import profile_label

from ...models._queue_budget import role_limit_is_over, row_queue_budget
from ...models._row_urgency import row_urgency
from ...models.agent import Agent
from ...models.agent_runner_slots import format_scaled_capacity
from .._queue_weight_badge import (
    QUEUE_CAPACITY_BADGE_NUMBER_STYLE,
    queue_capacity_badge_number_style,
    urgency_label,
)
from ._queue_reason import (
    QUEUE_DIM_STYLE,
    QUEUE_WORD_STYLE,
    QueueReasonFacts,
    QueueShare,
    format_amount,
    limit_number_style,
    queue_share,
    role_source,
)


def row_limit_facts(
    row: Agent,
    *,
    machine_limit: float | None,
    remote: bool,
) -> QueueReasonFacts:
    """Return what *row*'s own fields say about its weight and its limit."""
    capacity, multiplier = row_queue_budget(row)
    if row.queue_weight_invalid:
        weight = None
    else:
        weight = DEFAULT_QUEUE_WEIGHT if row.queue_weight is None else row.queue_weight
    own_limit = capacity is not None or multiplier is not None
    limit = _row_admission_limit(
        row, capacity, multiplier, weight, machine_limit, remote=remote
    )
    urgency = row.queue_capacity_urgency
    view = row_urgency(row)
    if not own_limit and view is not None and view.limit is not None:
        # A turn that runs keeps only its level, so this is what that gives now.
        own_limit, limit, urgency = True, view.limit, view.level
    return QueueReasonFacts(
        weight=weight,
        weight_explicit=row.queue_weight_explicit,
        limit=limit,
        own_limit=own_limit,
        machine_limit=machine_limit,
        capacity=capacity,
        share=queue_share(multiplier, machine_limit),
        role=row.queue_capacity_role if own_limit else None,
        urgency=None if role_limit_is_over(row) else urgency,
        profile=None if view is None else view.profile,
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
    applies the machine limit, lifts the budget to the agent's weight, and holds a
    role's budget to the machine limit.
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
        from_role=row.queue_capacity_bounded,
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


def own_limit_explanation(
    facts: QueueReasonFacts, *, remote: str | None, stated: bool
) -> Text | None:
    """Return the line that explains the own limit in a queued agent's sentence.

    *stated* says whether that sentence already names an amount for the own limit. A
    typed limit in whole units explains itself, and a role's needs its role named.
    """
    if facts.urgency is not None:
        return _urgency_limit_text(facts)
    share = facts.share
    if share is None:
        return _role_units_explanation(facts) if facts.role is not None else None
    if share.units is None:
        return _unknown_share("share" if stated else "own limit", share, facts, remote)
    text = share_equation(share.label, share.units, share.number_style)
    text.append(f" of {machine_limit_words(facts.machine_limit)}{role_source(facts)}")
    change = _admission_change(facts)
    if change is not None:
        text.append(" · ", style=QUEUE_DIM_STYLE)
        text.append(change)
    return text


def urgency_text(level: int) -> Text:
    """Return ``urgency U2``, for a level whose limit is not known or not used."""
    text = Text("urgency ", style=QUEUE_WORD_STYLE)
    text.append(urgency_label(level), style=QUEUE_CAPACITY_BADGE_NUMBER_STYLE)
    return text


def _urgency_limit_text(facts: QueueReasonFacts) -> Text:
    """Return ``own limit 28 = U2 · Active``, as far as each part is known.

    The number is the one that counts at admission, so a raise or a cut is in it.
    """
    assert facts.urgency is not None
    share = facts.share
    if facts.limit is not None:
        amount = format_amount(facts.limit)
        style = limit_number_style(facts.limit, facts.machine_limit)
    elif facts.capacity is not None:
        amount, style = str(facts.capacity), _capacity_style(facts)
    elif share is not None:
        amount, style = share.label, share.number_style
    else:
        return urgency_text(facts.urgency)
    text = Text(
        "own limit " if facts.own_limit else "machine limit ", style=QUEUE_WORD_STYLE
    )
    text.append(amount, style=style)
    text.append(" = ")
    text.append(urgency_label(facts.urgency), style=QUEUE_CAPACITY_BADGE_NUMBER_STYLE)
    if facts.profile is not None:
        text.append(" · ", style=QUEUE_DIM_STYLE)
        text.append(profile_label(facts.profile))
    return text


def _role_units_explanation(facts: QueueReasonFacts) -> Text | None:
    """Return ``own limit 48, cut to the machine limit 32, from the worker role``."""
    if facts.capacity is None:
        return None
    text = Text("own limit ", style=QUEUE_WORD_STYLE)
    text.append(str(facts.capacity), style=_capacity_style(facts))
    change = _admission_change(facts)
    if change is not None:
        text.append(f", {change}")
    text.append(role_source(facts))
    return text


def _admission_change(facts: QueueReasonFacts) -> str | None:
    """Say how admission changes the own limit, or ``None`` when it does not."""
    units = facts.set_units
    if units is None or facts.limit is None:
        return None
    if facts.cuts_limit:
        return f"cut to the machine limit {format_amount(facts.limit)}"
    if facts.raises_share or (facts.share is None and facts.limit > units > 0):
        return f"raised to {format_amount(facts.limit)} {_raise_reason(facts)}"
    return None


def _raise_reason(facts: QueueReasonFacts) -> str:
    """Say why a limit was raised, also when the machine limit stopped it short."""
    if (
        facts.weight is not None
        and facts.limit is not None
        and facts.limit < facts.weight
    ):
        return "toward its weight, as far as the machine limit"
    return "to fit its weight"


def _capacity_style(facts: QueueReasonFacts) -> str:
    return queue_capacity_badge_number_style(
        facts.capacity, explicit=True, effective_limit=facts.machine_limit
    )


def own_limit_text(
    facts: QueueReasonFacts, *, remote: str | None, finished: bool = False
) -> Text | None:
    """Return the own limit as one part of the field, or ``None`` without one."""
    if facts.urgency is not None:
        return _urgency_limit_text(facts)
    if facts.share is not None:
        return _share_text(facts, facts.share, remote=remote, finished=finished)
    capacity = facts.capacity
    if capacity is None:
        return None
    style = (
        queue_capacity_badge_number_style(capacity, explicit=True, effective_limit=None)
        if finished
        else _capacity_style(facts)
    )
    text = Text("own limit ", style=QUEUE_WORD_STYLE)
    if not finished and facts.limit is not None and facts.cuts_limit:
        _append_limit_amount(text, facts.limit, facts)
        text.append(", cut from ")
        text.append(str(capacity), style=style)
        text.append(" to the machine limit")
    elif not finished and facts.limit is not None and facts.limit > capacity > 0:
        text.append(format_amount(facts.limit), style=style)
        text.append(f", raised from {capacity} {_raise_reason(facts)}")
    else:
        text.append(str(capacity), style=style)
        if capacity == 0 and not finished:
            text.append(", so it starts only when nothing is in use")
    text.append(role_source(facts))
    return text


def _append_limit_amount(text: Text, limit: float, facts: QueueReasonFacts) -> None:
    text.append(
        format_amount(limit), style=limit_number_style(limit, facts.machine_limit)
    )


def _share_text(
    facts: QueueReasonFacts,
    share: QueueShare,
    *,
    remote: str | None,
    finished: bool,
) -> Text:
    if finished:
        # Nothing recorded the limit it ran under, so name today's as today's.
        text = _unknown_share("own limit", share, facts, remote)
        if share.units is not None and facts.machine_limit is not None:
            text.append(" (")
            text.append(format_scaled_capacity(share.units), style=share.number_style)
            text.append(
                f" at the current limit of {format_amount(facts.machine_limit)})"
            )
        return text
    if share.units is None:
        if facts.limit is None:
            return _unknown_share("own limit", share, facts, remote)
        text = Text("own limit ", style=QUEUE_WORD_STYLE)
        text.append(format_amount(facts.limit), style=share.number_style)
        text.append(" · ", style=QUEUE_DIM_STYLE)
        text.append_text(_unknown_share("share", share, facts, remote))
        return text
    text = Text("own limit ", style=QUEUE_WORD_STYLE)
    if facts.limit is not None and (facts.cuts_limit or facts.raises_share):
        _append_limit_amount(text, facts.limit, facts)
        text.append(", cut from " if facts.cuts_limit else ", raised from ")
        text.append(format_scaled_capacity(share.units), style=share.number_style)
        text.append(
            " to the machine limit" if facts.cuts_limit else f" {_raise_reason(facts)}"
        )
        text.append(" · ", style=QUEUE_DIM_STYLE)
    text.append_text(share_equation(share.label, share.units, share.number_style))
    text.append(f" of {machine_limit_words(facts.machine_limit)}{role_source(facts)}")
    return text


def _unknown_share(
    words: str, share: QueueShare, facts: QueueReasonFacts, remote: str | None
) -> Text:
    text = Text(f"{words} ", style=QUEUE_WORD_STYLE)
    text.append(share.label, style=share.number_style)
    text.append(f" of {machine_limit_words(None, remote)}{role_source(facts)}")
    return text
