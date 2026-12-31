"""The deck header's ``Queue:`` field: place in line, reason, and units.

A queued agent gets its place and then the reason it has not started. Every other
agent gets one line about the units it needs, holds, or needed, or no field when
there is nothing to say.

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

from collections.abc import MutableMapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING

from rich.console import Console, ConsoleOptions, RenderResult
from rich.table import Table
from rich.text import Text

from sase.agent.status_buckets import (
    PRE_RUN_WAIT_STATUSES,
    QUEUED_STATUS,
    QUEUED_STATUS_COLOR,
    agent_status_bucket,
)
from sase.core.runner_slots import DEFAULT_QUEUE_WEIGHT
from sase.core.time import local_now, parse_local, to_local

from ...models.agent import Agent, format_compact_duration, wait_display_agent
from ...models.agent_runner_slots import format_queue_weight_badge_value
from ...models.agent_session_members import (
    concrete_agent_session_turn_rows,
    current_agent_session_turn_row,
    is_sequential_agent_session_container,
    row_displays_live_monitor,
    row_shows_settled_gate_label,
)
from ...models.agent_time import queued_for_label
from .._queue_weight_badge import (
    QUEUE_WEIGHT_BADGE_NUMBER_STYLE,
    queue_capacity_badge_number_style,
)
from ._queue_reason import (
    QUEUE_DIM_STYLE,
    QueueReason,
    QueueReasonFacts,
    entry_reason_facts,
    entry_was_evaluated,
    format_amount,
    format_units,
    queue_reason,
    usable_limit,
)

if TYPE_CHECKING:
    from ._agent_queue_section import RunnerQueueSelection

QUEUE_FIELD_SECTION_ID = "queue-field"
_QUEUE_FIELD_LABEL = "Queue: "
_QUEUE_FIELD_LABEL_STYLE = "bold #87D7FF"
QUEUE_WORD_STYLE = "#BCBCBC"

_FINISHED_BUCKETS = frozenset({"Done", "Failed"})
_PAUSED_TEXT = {
    "pending_question": "holds no units while it waits for an answer",
    "pending_gate": "holds no units while its gate is open",
}
_UNKNOWN_CHARGE_TEXT = {
    "no_entry": "not in the latest scan",
    "unavailable": "this machine's load could not be read",
    "no_pid": "no process recorded",
    "invalid_weight": "its weight is not valid",
}


@dataclass(slots=True)
class ResponsiveQueueSection:
    """``Queue:`` lines that wrap beneath their own value column.

    ``compact`` is the collapsed header's chip, for queued agents only.
    """

    lines: tuple[Text, ...]
    compact: Text | None = None

    @property
    def logical_text(self) -> Text:
        """Return the styled, unwrapped field used for inspection and search."""
        text = Text(end="")
        for index, line in enumerate(self.lines):
            if index == 0:
                text.append(_QUEUE_FIELD_LABEL, style=_QUEUE_FIELD_LABEL_STYLE)
            else:
                text.append(" " * len(_QUEUE_FIELD_LABEL))
            text.append_text(line)
            text.append("\n")
        return text

    def append_to(
        self,
        text: Text,
        responsive_ranges: MutableMapping[str, tuple[int, int]] | None,
    ) -> None:
        """Append the field and record where its responsive form goes."""
        start = len(text)
        text.append_text(self.logical_text)
        if responsive_ranges is not None:
            responsive_ranges[QUEUE_FIELD_SECTION_ID] = (start, len(text))

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        table = Table.grid(padding=0)
        table.add_column(width=len(_QUEUE_FIELD_LABEL), no_wrap=True)
        table.add_column(overflow="fold")
        for index, line in enumerate(self.lines):
            line.overflow = "fold"
            line.no_wrap = False
            label = (
                Text(_QUEUE_FIELD_LABEL, style=_QUEUE_FIELD_LABEL_STYLE)
                if index == 0
                else Text()
            )
            table.add_row(label, line)
        yield from console.render(table, options)


@dataclass(frozen=True, slots=True)
class _QueuedPlace:
    """What the views say about one queued row."""

    place: Text
    details: tuple[Text, ...]
    chip_place: str
    reason: QueueReason | None

    @property
    def line(self) -> Text:
        return join_queue_parts((self.place, *self.details))


def join_queue_parts(parts: Sequence[Text]) -> Text:
    """Join field parts with the dim separator."""
    text = Text()
    for index, part in enumerate(parts):
        if index:
            text.append(" · ", style=QUEUE_DIM_STYLE)
        text.append_text(part)
    return text


def row_is_queued(agent: Agent) -> bool:
    """Return whether *agent* is at runner admission right now.

    Monitors and custom gates paint free-text labels, so ``QUEUED`` or ``WAITING``
    on such a row can be only a word. A real rank settles it, and so does a rank on
    a row that still reads ``WAITING``. A request time alone does not: the agent may
    still be waiting on its dependencies.
    """
    if agent.is_named_proc or agent.is_workflow_step_child:
        return False
    if agent.status not in PRE_RUN_WAIT_STATUSES:
        return False
    waiter = wait_display_agent(agent)
    if waiter.runner_slot_queue_position is not None:
        return True
    return (
        agent.status == QUEUED_STATUS
        and not row_shows_settled_gate_label(waiter)
        and not row_displays_live_monitor(waiter)
    )


def build_queue_section(
    agent: Agent,
    selection: RunnerQueueSelection | None = None,
    *,
    now: datetime | None = None,
) -> ResponsiveQueueSection | None:
    """Return the field for one agent row, or ``None`` with nothing to say."""
    if agent.is_clan_container or agent.is_named_proc or agent.is_workflow_step_child:
        return None
    if row_is_queued(agent):
        return _queued_section(agent, selection, now=now)
    parts = _unit_parts(agent)
    return ResponsiveQueueSection((join_queue_parts(parts),)) if parts else None


def _queued_section(
    agent: Agent,
    selection: RunnerQueueSelection | None,
    *,
    now: datetime | None,
) -> ResponsiveQueueSection:
    queued = queued_place(agent, selection, now=now)
    lines = [queued.line]
    reason = queued.reason
    settings: list[Text] = []
    if (reason is None or reason.needs_settings) and not _hides_settings(agent):
        settings = _setting_parts(
            wait_display_agent(agent),
            "needs",
            machine_limit=_machine_limit(agent),
            priority=False,
        )
    second = [*([reason.long] if reason is not None else []), *settings]
    if second:
        lines.append(join_queue_parts(second))
    compact = Text()
    compact.append(queued.chip_place, style=f"bold {QUEUED_STATUS_COLOR}")
    if reason is not None:
        compact.append(" · ", style=QUEUE_DIM_STYLE)
        compact.append(reason.short, style=reason.short_style)
    return ResponsiveQueueSection(tuple(lines), compact)


def queued_place(
    agent: Agent,
    selection: RunnerQueueSelection | None = None,
    *,
    now: datetime | None = None,
) -> _QueuedPlace:
    """Return a queued row's place, age, priority, and reason.

    Facts come from the matched Rust waiter, then from the waiting row.
    """
    waiter = wait_display_agent(agent)
    remote = _remote_machine(agent)
    if now is None:
        now = selection.now if selection is not None else local_now()
    if selection is not None:
        entry = selection.entry
        position: int | None = selection.rank
        size: int | None = selection.total
        requested_at = entry.slot_requested_at or waiter.slot_requested_at
    else:
        position = waiter.runner_slot_queue_position
        size = waiter.runner_slot_queue_size
        requested_at = waiter.slot_requested_at

    if position is not None:
        place = Text()
        place.append(f"#{position}", style=f"bold {QUEUED_STATUS_COLOR}")
        chip = f"Queue #{position}"
        if size is not None:
            place.append(f" of {size}", style=QUEUED_STATUS_COLOR)
            chip += f"/{size}"
    else:
        words = f"in line on {remote}" if remote else "in line, place not known yet"
        place = Text(words, style=QUEUED_STATUS_COLOR)
        chip = f"Queue: in line on {remote}" if remote else "Queue: in line"

    details: list[Text] = []
    age = queued_for_label(requested_at, now=now)
    if age is not None:
        details.append(Text(f"{age} in queue", style=QUEUED_STATUS_COLOR))
    if waiter.wait_priority_explicit and waiter.wait_priority is not None:
        details.append(
            Text(f"priority {waiter.wait_priority}", style=QUEUED_STATUS_COLOR)
        )
    return _QueuedPlace(
        place=place,
        details=tuple(details),
        chip_place=chip,
        reason=queue_reason(
            _waiter_facts(waiter, selection, remote=remote is not None, now=now)
        ),
    )


def _waiter_facts(
    waiter: Agent,
    selection: RunnerQueueSelection | None,
    *,
    remote: bool,
    now: datetime,
) -> QueueReasonFacts:
    machine_limit = None if remote else usable_limit(waiter.runner_effective_limit)
    in_use = None if remote else waiter.runner_occupied_capacity
    weight = (
        None
        if waiter.queue_weight_invalid
        else DEFAULT_QUEUE_WEIGHT
        if waiter.queue_weight is None
        else waiter.queue_weight
    )
    capacity, multiplier = _authored_limit(waiter)
    own_limit = capacity is not None or multiplier is not None
    row = QueueReasonFacts(
        weight=weight,
        limit=(
            _authored_admission_limit(waiter, machine_limit)
            if own_limit or waiter.runner_admission_limit is not None
            else machine_limit
        ),
        own_limit=own_limit,
        machine_limit=machine_limit,
        in_use=in_use,
        shortfall=waiter.runner_capacity_shortfall,
        blockers=waiter.runner_capacity_blockers,
        eligible=waiter.runner_eligible is True,
    )
    if selection is not None and entry_was_evaluated(selection.entry):
        facts = entry_reason_facts(
            selection.entry,
            machine_limit=usable_limit(selection.effective_limit) or machine_limit,
            in_use=selection.occupied_capacity,
        )
        return replace(
            facts,
            weight=None if weight is None else facts.weight,
            limit=facts.limit if facts.limit is not None else row.limit,
            shortfall=(
                facts.shortfall if facts.shortfall is not None else row.shortfall
            ),
        )
    if (
        waiter.runner_eligible is not None
        or waiter.runner_capacity_blockers
        or waiter.runner_admission_limit is not None
    ):
        return row
    # Nothing judged this waiter, so the hold its last poll recorded still counts.
    hold = _recorded_hold(waiter, now)
    return replace(row, blockers=(hold,) if hold is not None else ())


def _recorded_hold(waiter: Agent, now: datetime) -> dict[str, object] | None:
    if not waiter.held_by:
        return None
    message = f"held by {waiter.held_by}"
    if waiter.hold_expires_at is not None:
        expires = parse_local(float(waiter.hold_expires_at))
        if expires is not None:
            left = (to_local(expires) - to_local(now)).total_seconds()
            if left <= 0:
                return None
            message += f" (expires in {format_compact_duration(left)})"
    return {"code": "hold-barrier", "message": message}


def _unit_parts(agent: Agent) -> list[Text]:
    """Return the field parts for a row that is not queued."""
    bucket = agent_status_bucket(agent)
    hides_settings = _hides_settings(agent)
    if bucket in _FINISHED_BUCKETS:
        return (
            []
            if hides_settings
            else _setting_parts(
                wait_display_agent(agent), "needed", machine_limit=None, finished=True
            )
        )
    remote = _remote_machine(agent) is not None
    machine_limit = _machine_limit(agent)
    settings_row = None if hides_settings else _settings_row(agent, bucket)

    charge = None if remote else _charge_text(agent, bucket, machine_limit)
    if charge is None:
        if settings_row is None:
            return []
        verb = "requested" if remote and bucket != "Waiting" else "needs"
        return _setting_parts(settings_row, verb, machine_limit=machine_limit)

    if settings_row is None:
        return [charge]
    settings = _setting_parts(
        settings_row,
        "requested",
        machine_limit=machine_limit,
        charged=agent.capacity_charged if agent.capacity_state == "holding" else None,
    )
    requested = [part for part in settings if part.plain.startswith("requested ")]
    rest = [part for part in settings if not part.plain.startswith("requested ")]
    if agent.capacity_state == "holding":
        return [*requested, charge, *rest]
    return [charge, *requested, *rest]


def _charge_text(agent: Agent, bucket: str, machine_limit: float | None) -> Text | None:
    """Return what a live local row is charged, or ``None`` when that says nothing."""
    state = agent.capacity_state
    if state is None:
        return None
    if state == "holding":
        return holding_text(agent.capacity_charged, machine_limit)
    if state == "riding_claim":
        holder = (
            agent.capacity_claim_holder_name
            or (agent.capacity_claim_holder_dir or "").rsplit("/", 1)[-1]
        )
        return Text(
            f"shares units held by {holder or 'another turn'}", style=QUEUE_WORD_STYLE
        )
    if state == "not_holding" and agent.capacity_reason in _PAUSED_TEXT:
        return Text(_PAUSED_TEXT[agent.capacity_reason], style=QUEUE_WORD_STYLE)
    if bucket != "Running":
        return None
    if state in {"not_holding", "waiting"}:
        if agent.capacity_reason == "explicit_zero_weight":
            return holding_text(0.0, machine_limit)
        return Text("holds no units", style=QUEUE_WORD_STYLE)
    reason = _UNKNOWN_CHARGE_TEXT.get(agent.capacity_reason or "")
    return Text(
        f"units not known: {reason}" if reason else "units unknown",
        style=QUEUE_WORD_STYLE,
    )


def holding_text(charged: float | None, machine_limit: float | None) -> Text:
    """Return ``holds 4 of the machine's 32 units`` as far as it is known."""
    if charged is None:
        return Text("units unknown", style=QUEUE_WORD_STYLE)
    if charged == 0.0:
        return Text("holds no units (weight 0)", style=QUEUE_WORD_STYLE)
    text = Text("holds ", style=QUEUE_WORD_STYLE)
    text.append(format_amount(charged), style=QUEUE_WEIGHT_BADGE_NUMBER_STYLE)
    if machine_limit is not None and charged <= machine_limit:
        text.append(f" of the machine's {format_units(machine_limit)}")
        return text
    text.append(format_units(charged).removeprefix(format_amount(charged)))
    if machine_limit is not None:
        text.append(" · ", style=QUEUE_DIM_STYLE)
        text.append(f"machine limit {format_amount(machine_limit)}")
    return text


def _hides_settings(agent: Agent) -> bool:
    """Return whether the row's settings belong to the session it is part of."""
    return bool(
        agent.is_gate
        or agent.is_monitor
        or (agent.is_child_row and not agent.agent_session_parallel)
    )


def _settings_row(agent: Agent, bucket: str) -> Agent | None:
    """Return the row whose settings explain a live row's units.

    A session's starter keeps the settings it was launched with, while a later turn
    can hold the units under its own. ``None`` when more than one turn could be meant.
    """
    if bucket == "Waiting" or not is_sequential_agent_session_container(agent):
        return wait_display_agent(agent)
    turns = [
        turn
        for turn in concrete_agent_session_turn_rows(agent)
        if turn.identity != agent.identity and not turn.is_workflow_step_child
    ]
    if agent.capacity_state == "holding":
        holders = [turn for turn in turns if turn.capacity_state == "holding"]
        if not holders:
            return agent
        if len(holders) == 1 and holders[0].capacity_charged == agent.capacity_charged:
            return holders[0]
        return None
    if not turns:
        return agent
    return current_agent_session_turn_row(agent)


def _setting_parts(
    row: Agent,
    verb: str,
    *,
    machine_limit: float | None,
    finished: bool = False,
    priority: bool = True,
    charged: float | None = None,
) -> list[Text]:
    """Return only what was set: units, own limit, and priority.

    A request equal to *charged* is left out, since the charge already says it.
    """
    parts: list[Text] = []
    weight = row.queue_weight
    if (
        not row.queue_weight_invalid
        and weight is not None
        and format_queue_weight_badge_value(weight, explicit=row.queue_weight_explicit)
        is not None
        and (charged is None or format_amount(weight) != format_amount(charged))
    ):
        text = Text(f"{verb} ", style=QUEUE_WORD_STYLE)
        text.append(format_amount(weight), style=QUEUE_WEIGHT_BADGE_NUMBER_STYLE)
        text.append(format_units(weight).removeprefix(format_amount(weight)))
        parts.append(text)
    limit = _own_limit_text(row, machine_limit, finished=finished)
    if limit is not None:
        parts.append(limit)
    if priority and row.wait_priority_explicit and row.wait_priority is not None:
        parts.append(Text(f"priority {row.wait_priority}", style=QUEUE_WORD_STYLE))
    return parts


def _authored_limit(row: Agent) -> tuple[int | None, float | None]:
    """Return the limit *row* set, as units or as a valid multiplier."""
    capacity = (
        row.queue_capacity if row.queue_capacity is not None else row.wait_runners
    )
    if capacity is not None and (
        row.queue_capacity_explicit or row.wait_runners_explicit
    ):
        return capacity, None
    if row.queue_capacity_multiplier is None:
        return None, None
    from sase.macro.queue_directive import format_queue_capacity_multiplier

    if format_queue_capacity_multiplier(row.queue_capacity_multiplier) is None:
        return None, None
    return None, row.queue_capacity_multiplier


def _authored_admission_limit(row: Agent, machine_limit: float | None) -> float | None:
    """Return the units that *row*'s own limit comes to at admission.

    The waiter's own admission snapshot wins. Without one, the shared Rust rule
    applies the machine limit and lifts the budget to the agent's weight.
    """
    if row.runner_admission_limit is not None:
        return row.runner_admission_limit
    if row.queue_weight_invalid:
        return None
    from sase.macro.queue_directive import queue_admission_limit

    capacity, multiplier = _authored_limit(row)
    return queue_admission_limit(
        capacity=capacity,
        explicit=capacity is not None,
        multiplier=multiplier,
        weight=DEFAULT_QUEUE_WEIGHT if row.queue_weight is None else row.queue_weight,
        effective_limit=machine_limit,
    )


def _own_limit_text(
    row: Agent, machine_limit: float | None, *, finished: bool
) -> Text | None:
    """Return ``own limit 19.2 = 0.6x of 32`` or the form that fits what is known."""
    capacity, multiplier = _authored_limit(row)
    if capacity is None and multiplier is None:
        return None
    style = queue_capacity_badge_number_style(
        capacity,
        explicit=True,
        effective_limit=machine_limit,
        multiplier=multiplier,
    )
    text = Text("own limit ", style=QUEUE_WORD_STYLE)
    admission = None if finished else _authored_admission_limit(row, machine_limit)
    if capacity is not None:
        if admission is not None and admission > capacity > 0:
            text.append(format_amount(admission), style=style)
            text.append(f", raised from {capacity} to fit its weight")
        else:
            text.append(str(capacity), style=style)
            if capacity == 0 and not finished:
                text.append(", so it starts only when nothing is in use")
        return text

    from sase.macro.queue_directive import format_queue_capacity_multiplier
    from sase.macro.queue_units import queue_multiplier_units

    label = format_queue_capacity_multiplier(multiplier) or ""
    whole = (
        "the machine limit" if machine_limit is None else format_amount(machine_limit)
    )
    units = None if finished else queue_multiplier_units(multiplier, machine_limit)
    if units is not None and admission is not None and admission > units:
        text.append(format_amount(admission), style=style)
        text.append(f", raised from {label} of {whole} to fit its weight")
    elif units is not None or admission is not None:
        text.append(
            format_amount(units if units is not None else admission or 0.0),
            style=style,
        )
        text.append(f" = {label} of {whole}")
    else:
        text.append(label, style=style)
        text.append(" of the machine limit")
    return text


def _remote_machine(agent: Agent) -> str | None:
    return agent.fleet_origin_alias or wait_display_agent(agent).fleet_origin_alias


def _machine_limit(agent: Agent) -> float | None:
    """Return this machine's limit for a local row; a remote row has another."""
    if _remote_machine(agent) is not None:
        return None
    limit = usable_limit(agent.runner_effective_limit)
    if limit is None:
        limit = usable_limit(wait_display_agent(agent).runner_effective_limit)
    return limit
