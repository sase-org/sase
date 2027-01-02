"""Say in plain words why a queued agent has not started.

The deck header's ``Queue:`` field, its collapsed chip, and the queue ladder all
render from here, so they cannot disagree. Rust decides what blocks a waiter and by
how much; this module only words its answer.

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from rich.text import Text

from sase.agent.status_buckets import QUEUED_STATUS_COLOR

from ...models.agent_runner_slots import (
    RunnerQueueEntry,
    format_capacity_value,
    format_scaled_capacity,
)
from .._queue_weight_badge import (
    QUEUE_CAPACITY_BADGE_NUMBER_STYLE,
    QUEUE_CAPACITY_BADGE_OVER_LIMIT_STYLE,
    QUEUE_WEIGHT_BADGE_NUMBER_STYLE,
)

CANNOT_START_STYLE = "#FFAF5F"
QUEUE_DIM_STYLE = "dim"
QUEUE_WORD_STYLE = "#BCBCBC"

# Rust rounds nothing, so sums of fractional weights can miss by a few ulps.
_TOLERANCE = 1e-9
# Rust reports ``f64::MAX`` when it cannot work the amount out.
_UNUSABLE_AMOUNT = 1e15

_CANNOT_START, _HELD, _CAPACITY, _OTHER = range(4)


@dataclass(frozen=True, slots=True)
class QueueShare:
    """An own limit set as a share of the machine limit (``0.6x``, ``5/8``).

    ``units`` is what the share comes to before any raise to the agent's weight, or
    ``None`` while the machine limit is unknown.
    """

    label: str
    units: float | None = None
    over_limit: bool = False

    @property
    def number_style(self) -> str:
        return (
            QUEUE_CAPACITY_BADGE_OVER_LIMIT_STYLE
            if self.over_limit
            else QUEUE_CAPACITY_BADGE_NUMBER_STYLE
        )


def queue_share(multiplier: float | None, machine_limit: object) -> QueueShare | None:
    """Return the share that a valid *multiplier* takes of *machine_limit*."""
    if multiplier is None:
        return None
    from sase.macro.queue_directive import format_queue_capacity_multiplier
    from sase.macro.queue_units import queue_multiplier_units

    label = format_queue_capacity_multiplier(multiplier)
    if label is None:
        return None
    return QueueShare(
        label, queue_multiplier_units(multiplier, machine_limit), multiplier > 1.0
    )


@dataclass(frozen=True, slots=True)
class QueueReasonFacts:
    """What is known about one waiter. ``None`` always means unknown, never zero.

    ``limit`` is the limit this waiter is admitted against. ``own_limit`` says
    whether that comes from its own ``%queue`` setting or from the machine. That
    setting is either ``capacity``, in units, or ``share``. ``role`` names the role
    that supplied it, and is ``None`` for a typed one.

    ``urgency`` is the level that supplied the limit, and ``profile`` the urgency
    profile that it was looked up in.
    """

    weight: float | None = None
    limit: float | None = None
    own_limit: bool = False
    machine_limit: float | None = None
    in_use: float | None = None
    shortfall: float | None = None
    blockers: tuple[Mapping[str, Any], ...] = ()
    eligible: bool = False
    weight_explicit: bool = False
    capacity: int | None = None
    share: QueueShare | None = None
    role: str | None = None
    urgency: int | None = None
    profile: str | None = None

    @property
    def set_units(self) -> float | None:
        """Return what the own setting comes to, as the row's badge draws it."""
        if self.share is not None:
            return self.share.units
        return None if self.capacity is None else float(self.capacity)

    @property
    def cuts_limit(self) -> bool:
        """Return whether the machine limit holds a role's larger limit down."""
        units = self.set_units
        return (
            self.role is not None
            and units is not None
            and self.limit is not None
            and self.limit < units - _TOLERANCE
        )

    @property
    def limit_is_share(self) -> bool:
        """Return whether ``limit`` is the share's own number, not a raised one."""
        units = None if self.share is None else self.share.units
        return (
            units is not None
            and self.limit is not None
            and abs(self.limit - units) <= _TOLERANCE
        )

    @property
    def raises_share(self) -> bool:
        """Return whether admission lifts the share to fit the agent's weight."""
        units = None if self.share is None else self.share.units
        return (
            units is not None
            and self.weight is not None
            and self.limit is not None
            and self.limit > units + _TOLERANCE
        )


@dataclass(frozen=True, slots=True)
class QueueReason:
    """One waiter's reason: the full sentence and its few-word form."""

    long: Text
    short: str
    cannot_start: bool
    # The sentence leaves out what the agent asked for, so say it separately.
    needs_settings: bool
    # The sentence names an amount for the agent's own limit.
    states_own_limit: bool = False
    # The sentence also names the role that its whole-unit limit comes from.
    names_role: bool = False

    @property
    def short_style(self) -> str:
        return CANNOT_START_STYLE if self.cannot_start else QUEUED_STATUS_COLOR


@dataclass(frozen=True, slots=True)
class _Segment:
    rank: int
    long: str
    short: str
    arithmetic: bool = False
    states_use: bool = False
    states_limit: bool = False


def role_source(facts: QueueReasonFacts) -> str:
    """Return ``, from the worker role`` for a limit that a role supplied."""
    return "" if facts.role is None else f", from the {facts.role} role"


def format_units(value: float) -> str:
    """Return an amount with a matching noun: ``1 unit``, ``0.8 units``."""
    number = format_amount(value)
    return f"{number} unit" if number == "1" else f"{number} units"


def format_amount(value: float) -> str:
    """Return an amount of units the way the ``wN`` badge writes it."""
    return format_capacity_value(value, minimum_decimal=False)


def limit_number_style(limit: float, machine_limit: float | None) -> str:
    """Return the ``cN`` badge colour, gold above the machine limit."""
    if machine_limit is not None and limit > machine_limit + _TOLERANCE:
        return QUEUE_CAPACITY_BADGE_OVER_LIMIT_STYLE
    return QUEUE_CAPACITY_BADGE_NUMBER_STYLE


def entry_was_evaluated(entry: RunnerQueueEntry) -> bool:
    """Return whether Rust judged this waiter, rather than only listing it."""
    return entry.admission_limit is not None or entry.eligible or bool(entry.blockers)


def entry_reason_facts(
    entry: RunnerQueueEntry,
    *,
    machine_limit: float | None,
    in_use: float | None,
) -> QueueReasonFacts:
    """Return the facts one ladder entry carries."""
    own_limit = entry_has_own_limit(entry)
    limit = entry.admission_limit
    if limit is None and not own_limit:
        limit = machine_limit
    explicit = entry.threshold is not None and entry.wait_runners_explicit
    return QueueReasonFacts(
        weight=_finite(entry.requested_weight),
        limit=limit,
        own_limit=own_limit,
        machine_limit=machine_limit,
        in_use=in_use,
        shortfall=entry.capacity_shortfall,
        blockers=entry.blockers,
        eligible=entry.eligible,
        weight_explicit=entry.requested_weight_explicit,
        capacity=entry.threshold if explicit else None,
        share=None
        if explicit
        else queue_share(entry.capacity_multiplier, machine_limit),
    )


def entry_has_own_limit(entry: RunnerQueueEntry) -> bool:
    """Return whether the waiter set a limit, as units or as a multiplier."""
    if entry.threshold is not None and entry.wait_runners_explicit:
        return True
    if entry.capacity_multiplier is None:
        return False
    from sase.macro.queue_directive import format_queue_capacity_multiplier

    return format_queue_capacity_multiplier(entry.capacity_multiplier) is not None


def queue_reason(facts: QueueReasonFacts) -> QueueReason | None:
    """Return why the waiter has not started, or ``None`` when Rust did not say."""
    segments = _segments(facts)
    if not segments:
        return None
    text = Text()
    for index, segment in enumerate(segments):
        if index:
            text.append(" · ", style=QUEUE_DIM_STYLE)
        text.append(
            segment.long,
            style=(
                CANNOT_START_STYLE
                if segment.rank == _CANNOT_START
                else QUEUED_STATUS_COLOR
            ),
        )
    arithmetic = any(segment.arithmetic for segment in segments)
    if arithmetic:
        _append_arithmetic(
            text, facts, states_use=any(segment.states_use for segment in segments)
        )
    cannot_start = segments[0].rank == _CANNOT_START
    return QueueReason(
        long=text,
        short=segments[0].short,
        cannot_start=cannot_start,
        needs_settings=not arithmetic and not cannot_start,
        states_own_limit=(
            facts.own_limit
            and facts.limit is not None
            and (arithmetic or any(segment.states_limit for segment in segments))
        ),
        names_role=arithmetic and _arithmetic_names_role(facts),
    )


def _segments(facts: QueueReasonFacts) -> tuple[_Segment, ...]:
    if not facts.blockers:
        if facts.eligible:
            return (
                _Segment(_OTHER, "ready to start", "ready to start", arithmetic=True),
            )
        return ()
    codes = {blocker.get("code") for blocker in facts.blockers}
    # Rust goes on with a default weight or a partial load after these errors, so
    # whatever it works out from them says nothing about this waiter.
    unfounded: set[object] = {"capacity-condition"}
    if "invalid-request-weight" in codes:
        unfounded |= {
            "insufficient-capacity",
            "weight-exceeds-limit",
            "capacity-overflow",
        }
    if "capacity-snapshot-invalid" in codes:
        unfounded |= {"insufficient-capacity", "capacity-overflow"}
    segments: dict[str, _Segment] = {}
    for blocker in facts.blockers:
        if blocker.get("code") in unfounded:
            continue
        segment = _blocker_segment(blocker, facts)
        if segment is not None:
            segments.setdefault(segment.long, segment)
    return tuple(sorted(segments.values(), key=lambda segment: segment.rank))


def _blocker_segment(
    blocker: Mapping[str, Any], facts: QueueReasonFacts
) -> _Segment | None:
    code = blocker.get("code")
    if code == "insufficient-capacity":
        return _shortfall_segment(facts)
    if code == "queue-order":
        return _Segment(
            _OTHER, "fits now, waiting its turn", "waiting its turn", arithmetic=True
        )
    if code == "deference-window":
        return _Segment(
            _OTHER,
            "fits now, briefly yielding to higher priority",
            "yielding to priority",
            arithmetic=True,
        )
    if code == "weight-exceeds-limit":
        return _Segment(
            _CANNOT_START,
            _exceeds_limit_text(blocker, facts),
            "cannot start",
            states_limit=True,
        )
    if code == "invalid-request-weight":
        return _cannot_start("cannot start: its weight is not valid")
    if code == "invalid-capacity-limit":
        return _cannot_start("cannot start: the machine limit is not valid")
    if code == "capacity-overflow":
        return _cannot_start(
            "cannot start because the total load is too large to calculate"
        )
    if code == "capacity-snapshot-invalid":
        return _Segment(
            _CAPACITY,
            "waiting: this machine's load cannot be counted right now",
            "load unknown",
        )
    message = _blocker_message(blocker)
    if message is None:
        return None
    return _Segment(_HELD if code == "hold-barrier" else _OTHER, message, message)


def _cannot_start(long: str) -> _Segment:
    return _Segment(_CANNOT_START, long, "cannot start")


def _blocker_message(blocker: Mapping[str, Any]) -> str | None:
    """Return Rust's own sentence, or the most that the blocker still says."""
    message = blocker.get("message")
    if isinstance(message, str) and message.strip():
        return message.strip().removesuffix(".")
    code = blocker.get("code")
    if code == "hold-barrier":
        return f"held by {blocker.get('held_by') or 'another agent'}"
    if isinstance(code, str) and code:
        return f"blocked: {code.replace('-', ' ')}"
    return None


def _shortfall_segment(facts: QueueReasonFacts) -> _Segment:
    if facts.weight == 0.0 and facts.limit is not None and facts.limit > 0.0:
        # It takes no units, but Rust still wants some to be free.
        limit = format_units(facts.limit)
        return _Segment(
            _CAPACITY,
            f"waiting for use to fall below {limit}",
            f"needs load below {format_amount(facts.limit)}",
            arithmetic=True,
        )
    shortfall = facts.shortfall
    if (
        shortfall is None
        or not math.isfinite(shortfall)
        or not _TOLERANCE < shortfall < _UNUSABLE_AMOUNT
    ):
        return _Segment(
            _CAPACITY,
            "waiting for units to free up",
            "waiting for units",
            arithmetic=True,
        )
    units = format_units(shortfall)
    if facts.in_use is None or shortfall < facts.in_use - _TOLERANCE:
        return _Segment(
            _CAPACITY,
            f"waiting for {units} to free up",
            f"waiting for {units}",
            arithmetic=True,
        )
    single = units == "1 unit"
    return _Segment(
        _CAPACITY,
        f"waiting for {'the' if single else 'all'} {units} in use to free up",
        f"waiting for {units}" if single else f"waiting for all {units}",
        arithmetic=True,
        states_use=True,
    )


def _exceeds_limit_text(blocker: Mapping[str, Any], facts: QueueReasonFacts) -> str:
    weight = facts.weight
    if weight is None:
        weight = _finite(blocker.get("needed_capacity"))
    limit = facts.limit
    if limit is None:
        limit = _finite(blocker.get("admission_limit"))
    needs = "more units" if weight is None else format_units(weight)
    name = "its own limit" if facts.own_limit else "the machine limit"
    if limit is None:
        return f"cannot start: needs {needs}, which is above {name}"
    return f"cannot start: needs {needs}, but {name} is {format_amount(limit)}"


def _arithmetic_names_role(facts: QueueReasonFacts) -> bool:
    """Return whether the arithmetic's limit is the whole number that the role set."""
    return (
        facts.role is not None
        and facts.capacity is not None
        and facts.limit is not None
        and abs(facts.limit - facts.capacity) <= _TOLERANCE
    )


def _append_arithmetic(
    text: Text, facts: QueueReasonFacts, *, states_use: bool
) -> None:
    """Append `` (needs 4, 23 in use, own limit 16)`` from the known facts.

    An own limit that is a share's own number has the star that the row gives it.
    """
    parts: list[tuple[tuple[str, str], ...]] = []
    if facts.weight is not None:
        parts.append(
            (
                ("needs ", QUEUE_DIM_STYLE),
                (format_amount(facts.weight), QUEUE_WEIGHT_BADGE_NUMBER_STYLE),
            )
        )
    if facts.in_use is not None and not states_use:
        parts.append(((f"{format_amount(facts.in_use)} in use", QUEUE_DIM_STYLE),))
    if facts.limit is not None:
        parts.append(
            (
                (
                    "own limit " if facts.own_limit else "machine limit ",
                    QUEUE_DIM_STYLE,
                ),
                (
                    format_scaled_capacity(facts.limit)
                    if facts.limit_is_share
                    else format_amount(facts.limit),
                    limit_number_style(facts.limit, facts.machine_limit),
                ),
                *(
                    ((role_source(facts), QUEUE_DIM_STYLE),)
                    if _arithmetic_names_role(facts)
                    else ()
                ),
            )
        )
    if not parts:
        return
    text.append(" (", style=QUEUE_DIM_STYLE)
    for index, part in enumerate(parts):
        if index:
            text.append(", ", style=QUEUE_DIM_STYLE)
        for value, style in part:
            text.append(value, style=style)
    text.append(")", style=QUEUE_DIM_STYLE)


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None
