"""Quiet inline queue-capacity badges for agent rows and queue ladders."""

from __future__ import annotations

import math
from dataclasses import dataclass

from rich.text import Text

from sase.agent.status_buckets import agent_status_bucket
from sase.core.runner_slots import DEFAULT_QUEUE_WEIGHT

from ..models.agent import Agent
from ..models.agent_runner_slots import (
    format_capacity_value,
    format_queue_weight_badge_value,
    format_scaled_capacity,
)

QUEUE_WEIGHT_BADGE_PREFIX_STYLE = "dim"

# Occupancy mark family for charged runner capacity. ``▰N`` is what a
# Running-bucket row is charged right now (``▰0`` for an explicit zero-weight
# claim); ``▱`` is a Running row holding nothing (rider, unstarted, or
# pending human); ``▱?`` is unknown (no accounting entry, invalid weight,
# missing process evidence, or accounting unavailable). The ▰/▱ pair renders
# as single-cell text in the Fira Code / DejaVu / Noto Emoji snapshot stack
# with no emoji presentation, and neither glyph is an Agents-tab row token
# today: rows use ● ○ ◐ ▪ ◆ ★ ▲ ▼ ▸ ❯ ⚙ ⚠ ⚑ ⚡ ⚒ ⊛ ◌ ↻ ↺ ⧖ ✗ ✓ ⏳ … ▶ ⋔ ▣
# (the only ▰/▱ in the TUI is the prompt-completion frequency meter, a
# different surface). The filled/hollow pairing reads as a gauge segment, and
# the trailing ``?`` extends the hollow variant for the unknown case.
CAPACITY_MARK_HOLDING_GLYPH = "▰"
CAPACITY_MARK_IDLE_GLYPH = "▱"
CAPACITY_MARK_STYLE = "dim"
QUEUE_WEIGHT_BADGE_NUMBER_STYLE = "#87D7D7"
QUEUE_CAPACITY_BADGE_NUMBER_STYLE = "#87AFD7"
QUEUE_CAPACITY_BADGE_OVER_LIMIT_STYLE = "#FFD700"
_LEVEL_PREFIX = "U"


def budget_label_is_share(label: str) -> bool:
    """Return whether a budget label is a share (``0.6x``, ``5/8``) of the limit."""
    return label.endswith("x") or "/" in label


def urgency_label(level: int) -> str:
    """Return how a badge names an urgency level."""
    return f"{_LEVEL_PREFIX}{level}"


def budget_label_is_level(label: str) -> bool:
    """Return whether a budget label names an urgency level (``U2``)."""
    return label.startswith(_LEVEL_PREFIX)


@dataclass(frozen=True, slots=True)
class QueueBudgetBadge:
    """The authored budget label without its ``c`` prefix.

    A share is drawn as ``units``, what it comes to on this machine, with a star
    (``c12*``), or as ``c?`` while the machine limit is unknown. ``units`` stays
    ``None`` for every other label, which is drawn as it is.

    An urgency level stands in place of the limit that it gives. Its label, such as
    ``U2``, has no ``c``. ``typed_limit`` is a limit that somebody typed beside the
    level, which then counts instead (``U2 c10``).
    """

    label: str
    over_limit: bool
    units: float | None = None
    typed_limit: QueueBudgetBadge | None = None

    @property
    def number_style(self) -> str:
        return (
            QUEUE_CAPACITY_BADGE_OVER_LIMIT_STYLE
            if self.over_limit
            else QUEUE_CAPACITY_BADGE_NUMBER_STYLE
        )

    @property
    def plain(self) -> str:
        """Return the drawn text, for measuring."""
        return "".join(part for part, _style in self._segments())

    def _segments(self) -> tuple[tuple[str, str], ...]:
        prefix, number = "c", self.label
        if budget_label_is_level(self.label):
            prefix, number = self.label[0], self.label[1:]
        elif budget_label_is_share(self.label):
            number = format_scaled_capacity(self.units)
        own = ((prefix, QUEUE_WEIGHT_BADGE_PREFIX_STYLE), (number, self.number_style))
        if self.typed_limit is None:
            return own
        return (*own, (" ", ""), *self.typed_limit._segments())

    def append_to(self, text: Text, *, pad: bool = True) -> None:
        if pad:
            text.append(" ")
        for part, style in self._segments():
            text.append(part, style=style)


def append_queue_weight_badge(
    text: Text,
    weight: object,
    *,
    explicit: bool = False,
    pad: bool = True,
) -> bool:
    """Append ``wN`` for a non-default valid capacity weight, including ``w0``."""
    value = format_queue_weight_badge_value(weight, explicit=explicit)
    if value is None:
        return False
    if pad:
        text.append(" ")
    text.append("w", style=QUEUE_WEIGHT_BADGE_PREFIX_STYLE)
    text.append(value, style=QUEUE_WEIGHT_BADGE_NUMBER_STYLE)
    return True


def _append_agent_queue_weight_badge(
    text: Text, agent: Agent, request: Agent | None
) -> bool:
    """Append a row badge for weighted agent-bearing rows only."""
    if agent.is_monitor:
        if agent.queue_weight == 0 and agent.queue_weight_explicit:
            return append_queue_weight_badge(
                text,
                agent.queue_weight,
                explicit=True,
            )
        return False
    if (
        request is None
        or agent.is_named_proc
        or agent.is_gate
        or (agent.is_child_row and not agent.agent_session_parallel)
    ):
        return False
    return append_queue_weight_badge(
        text,
        request.queue_weight,
        explicit=request.queue_weight_explicit,
    )


def append_queue_capacity_badge(
    text: Text,
    capacity: object,
    *,
    explicit: bool,
    effective_limit: object | None = None,
    pad: bool = True,
    multiplier: object | None = None,
) -> bool:
    """Append ``cN``, or ``cN*`` for a share of the machine limit, when one is set."""
    badge = queue_budget_badge(
        capacity,
        explicit=explicit,
        effective_limit=effective_limit,
        multiplier=multiplier,
    )
    if badge is None:
        return False
    badge.append_to(text, pad=pad)
    return True


def queue_budget_badge(
    capacity: object,
    *,
    explicit: bool,
    effective_limit: object | None,
    multiplier: object | None,
) -> QueueBudgetBadge | None:
    """Return the badge for one authored budget, or ``None`` when none shows."""
    value = _format_queue_capacity_badge_value(
        capacity, explicit=explicit, multiplier=multiplier
    )
    if value is None:
        return None
    number_style = queue_capacity_badge_number_style(
        capacity,
        explicit=explicit,
        effective_limit=effective_limit,
        multiplier=multiplier,
    )
    units: float | None = None
    if budget_label_is_share(value):
        from sase.macro.queue_units import queue_multiplier_units

        units = queue_multiplier_units(multiplier, effective_limit)
    return QueueBudgetBadge(
        value, number_style == QUEUE_CAPACITY_BADGE_OVER_LIMIT_STYLE, units
    )


def _capacity_mark_text(agent: Agent) -> str | None:
    """Return the occupancy mark for one row, or ``None`` when it shows none.

    Marks draw on every Running-bucket agent row and clan container,
    including collapsed clans. Clan containers carry their summed member
    aggregate (see ``_apply_clan_capacity_aggregates``), so this reads the
    row's own stored fields in both cases. ``None`` capacity state means no
    report has been applied yet, which shows no mark rather than a guess.
    """
    if agent.capacity_state is None:
        return None
    if agent.is_workflow_step_child or agent.is_named_proc:
        return None
    if agent_status_bucket(agent) != "Running":
        return None
    if agent.capacity_state == "holding":
        charged = agent.capacity_charged
        if charged is None:
            return f"{CAPACITY_MARK_HOLDING_GLYPH}?"
        return (
            f"{CAPACITY_MARK_HOLDING_GLYPH}"
            f"{format_capacity_value(charged, minimum_decimal=False)}"
        )
    if agent.capacity_state in ("riding_claim", "waiting", "not_holding"):
        return CAPACITY_MARK_IDLE_GLYPH
    return f"{CAPACITY_MARK_IDLE_GLYPH}?"


def append_capacity_mark(text: Text, agent: Agent) -> bool:
    """Append the occupancy mark for *agent*'s row, if it shows one."""
    mark = _capacity_mark_text(agent)
    if mark is None:
        return False
    text.append(" ")
    text.append(mark, style=CAPACITY_MARK_STYLE)
    return True


def agent_queue_budget_badge(agent: Agent) -> QueueBudgetBadge | None:
    """Return the budget visible on this member's own row."""
    from ..models._queue_budget import queue_settings_row

    return _budget_badge(agent, queue_settings_row(agent))


def _budget_badge(agent: Agent, request: Agent | None) -> QueueBudgetBadge | None:
    from ..models._queue_budget import (
        hides_queue_settings,
        queue_machine_limit,
        row_queue_budget,
    )
    from ..models._row_urgency import level_in_place_of_limit

    if request is None or hides_queue_settings(agent):
        return None
    capacity, multiplier = row_queue_budget(request)
    limit = queue_budget_badge(
        capacity,
        explicit=True,
        effective_limit=queue_machine_limit(agent),
        multiplier=multiplier,
    )
    level = level_in_place_of_limit(request)
    if level is None:
        return limit
    if limit is None or request.queue_capacity_urgency is not None:
        return QueueBudgetBadge(
            urgency_label(level), limit is not None and limit.over_limit
        )
    return QueueBudgetBadge(urgency_label(level), False, typed_limit=limit)


def agent_queue_badges_key(agent: Agent) -> tuple[object, ...]:
    """Return what *agent*'s badges take from another row, such as a folded turn."""
    from ..models._queue_budget import queue_settings_row, requested_row_weight

    request = queue_settings_row(agent)
    return _budget_badge(agent, request), requested_row_weight(request)


def append_agent_queue_badges(text: Text, agent: Agent) -> bool:
    """Append authored row badges for agent-bearing rows only."""
    if agent.is_clan_container:
        # Clan rows draw the member budget before status and occupancy after counts.
        return False
    from ..models._queue_budget import (
        known_row_charge,
        queue_settings_row,
        requested_row_weight,
    )

    # Finding the row walks a session's turns, so each render asks once.
    request = queue_settings_row(agent)
    badge = _budget_badge(agent, request)
    charge, asked = known_row_charge(agent), requested_row_weight(request)
    # ``▰N`` stands in for ``wN`` when they are the same number. One unit is the
    # default, so beside a limit it is not worth a mark.
    if charge is not None and charge == asked and charge != DEFAULT_QUEUE_WEIGHT:
        marked = append_capacity_mark(text, agent)
    else:
        marked = _append_agent_queue_weight_badge(text, agent, request)
        if badge is None or (charge is not None and charge != asked):
            marked = append_capacity_mark(text, agent) or marked
    if badge is not None:
        badge.append_to(text)
    return marked or badge is not None


def _format_queue_capacity_badge_value(
    capacity: object,
    *,
    explicit: bool,
    multiplier: object | None = None,
) -> str | None:
    capacity_int = _queue_capacity_int(capacity)
    if capacity_int is not None and explicit:
        return str(capacity_int)
    # An implicit integer beside a multiplier is only its restored threshold.
    if multiplier is None:
        return None
    from sase.macro.queue_directive import format_queue_capacity_multiplier

    return format_queue_capacity_multiplier(multiplier)


def queue_capacity_badge_number_style(
    capacity: object,
    *,
    explicit: bool,
    effective_limit: object | None,
    multiplier: object | None = None,
) -> str:
    """Return the badge number style for an authored capacity value."""
    if _queue_capacity_int(capacity) is not None and (explicit or multiplier is None):
        if _capacity_over_effective_limit(
            capacity if explicit else None,
            effective_limit,
        ):
            return QUEUE_CAPACITY_BADGE_OVER_LIMIT_STYLE
        return QUEUE_CAPACITY_BADGE_NUMBER_STYLE
    if _multiplier_over_limit(multiplier):
        return QUEUE_CAPACITY_BADGE_OVER_LIMIT_STYLE
    return QUEUE_CAPACITY_BADGE_NUMBER_STYLE


def _multiplier_over_limit(multiplier: object | None) -> bool:
    """Return whether an authored multiplier exceeds unity."""
    if multiplier is None or isinstance(multiplier, bool):
        return False
    try:
        return float(str(multiplier)) > 1.0
    except (TypeError, ValueError):
        return False


def _capacity_over_effective_limit(
    capacity: object,
    effective_limit: object | None,
) -> bool:
    capacity_int = _queue_capacity_int(capacity)
    limit = _finite_float(effective_limit)
    if capacity_int is None or limit is None:
        return False
    return float(capacity_int) > limit


def _queue_capacity_int(capacity: object) -> int | None:
    if type(capacity) is int and capacity >= 0:
        return capacity
    return None


def _finite_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None
