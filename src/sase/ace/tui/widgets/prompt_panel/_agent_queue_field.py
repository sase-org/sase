"""The deck header's ``Queue:`` field: place in line, reason, and units.

A turn that asked for a role gets ``Role:`` lines right above it.

A queued agent gets its place and then the reason it has not started. Every other
agent gets one line about the units it needs, holds, or needed, or no field when
there is nothing to say.

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

from collections.abc import Iterator, MutableMapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING

from rich.console import Console, ConsoleOptions, RenderResult
from rich.table import Table
from rich.text import Text

from sase.agent.status_buckets import QUEUED_STATUS_COLOR, agent_status_bucket
from sase.core.time import local_now, parse_local, to_local

from ...models._queue_budget import (
    FINISHED_BUCKETS,
    hides_queue_settings,
    own_role_queue_fields,
    queue_machine_limit,
    queue_settings_row,
    remote_machine,
    row_is_queued,
    usable_limit,
)
from ...models._row_urgency import level_in_place_of_limit, row_urgency
from ...models.agent import Agent, format_compact_duration, wait_display_agent
from ...models.agent_runner_slots import format_queue_weight_badge_value
from ...models.agent_time import queued_for_label
from .._queue_weight_badge import QUEUE_WEIGHT_BADGE_NUMBER_STYLE
from ._agent_role_field import role_field_lines
from ._queue_own_limit import (
    own_limit_explanation,
    own_limit_text,
    row_limit_facts,
    urgency_text,
)
from ._queue_role_lines import queue_role_field_lines
from ._queue_reason import (
    QUEUE_DIM_STYLE,
    QUEUE_WORD_STYLE,
    QueueReason,
    QueueReasonFacts,
    entry_reason_facts,
    entry_was_evaluated,
    format_amount,
    format_units,
    queue_reason,
)

if TYPE_CHECKING:
    from ._agent_queue_section import RunnerQueueSelection

QUEUE_FIELD_SECTION_ID = "queue-field"
_QUEUE_FIELD_LABEL = "Queue: "
# Padded, so that both fields share one value column.
_ROLE_FIELD_LABEL = "Role:".ljust(len(_QUEUE_FIELD_LABEL))
_QUEUE_FIELD_LABEL_STYLE = "bold #87D7FF"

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
    ``role_lines`` are the ``Role:`` field, which wraps the same way.
    """

    lines: tuple[Text, ...]
    compact: Text | None = None
    role_lines: tuple[Text, ...] = ()

    def _rows(self) -> Iterator[tuple[str, Text]]:
        """Yield each line with its label, blank after a field's first line."""
        for label, lines in (
            (_ROLE_FIELD_LABEL, self.role_lines),
            (_QUEUE_FIELD_LABEL, self.lines),
        ):
            for index, line in enumerate(lines):
                yield (label if index == 0 else " " * len(label)), line

    @property
    def logical_text(self) -> Text:
        """Return the styled, unwrapped field used for inspection and search."""
        text = Text(end="")
        for label, line in self._rows():
            text.append(
                label, style="" if label.isspace() else _QUEUE_FIELD_LABEL_STYLE
            )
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
        for label, line in self._rows():
            line.overflow = "fold"
            line.no_wrap = False
            table.add_row(Text(label, style=_QUEUE_FIELD_LABEL_STYLE), line)
        yield from console.render(table, options)


@dataclass(frozen=True, slots=True)
class _QueuedPlace:
    """What the views say about one queued row."""

    place: Text
    details: tuple[Text, ...]
    chip_place: str
    reason: QueueReason | None
    facts: QueueReasonFacts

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
        section = _queued_section(agent, selection, now=now)
    else:
        parts = _unit_parts(agent)
        section = ResponsiveQueueSection((join_queue_parts(parts),) if parts else ())
    if not hides_queue_settings(agent):
        remote = remote_machine(agent)
        machine_limit = (
            usable_limit(selection.effective_limit)
            if selection is not None and remote is None
            else None
        )
        role_queue_lines = queue_role_field_lines(
            agent,
            machine_limit=(
                machine_limit
                if machine_limit is not None
                else queue_machine_limit(agent)
            ),
            remote=remote,
        )
        if role_queue_lines:
            section.lines = (*section.lines, *role_queue_lines)
    section.role_lines = role_field_lines(agent, now=now or local_now())
    return section if section.lines or section.role_lines else None


def _queued_section(
    agent: Agent,
    selection: RunnerQueueSelection | None,
    *,
    now: datetime | None,
) -> ResponsiveQueueSection:
    queued = queued_place(agent, selection, now=now)
    lines = [queued.line]
    reason, facts = queued.reason, queued.facts
    remote = remote_machine(agent)
    settings: list[Text] = []
    if (reason is None or reason.needs_settings) and not hides_queue_settings(agent):
        settings = _setting_parts(facts, "needs", remote=remote)
    second = [*([reason.long] if reason is not None else []), *settings]
    if second:
        lines.append(join_queue_parts(second))
    # Inline settings already explain the limit, and so can the sentence itself.
    if (
        not settings
        and not (reason is not None and reason.names_role)
        and not hides_queue_settings(agent)
    ):
        explanation = own_limit_explanation(
            facts,
            remote=remote,
            stated=reason is not None and reason.states_own_limit,
        )
        if explanation is not None:
            lines.append(explanation)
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
    remote = remote_machine(agent)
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
    facts = _waiter_facts(agent, selection, now=now)
    level = _level_beside_limit(waiter, facts)
    if level is not None:
        details.append(Text(f"urgency U{level}", style=QUEUED_STATUS_COLOR))
    return _QueuedPlace(
        place=place,
        details=tuple(details),
        chip_place=chip,
        reason=queue_reason(facts),
        facts=facts,
    )


def _level_beside_limit(row: Agent, facts: QueueReasonFacts) -> int | None:
    """Return *row*'s typed level when it covers the turn but sets no limit."""
    if facts.urgency is not None:
        return None
    view = row_urgency(row)
    if view is not None and not view.covers_turn:
        return None
    return level_in_place_of_limit(row)


def _waiter_facts(
    agent: Agent, selection: RunnerQueueSelection | None, *, now: datetime
) -> QueueReasonFacts:
    waiter = wait_display_agent(agent)
    remote = remote_machine(agent) is not None
    machine_limit = queue_machine_limit(agent)
    row = row_limit_facts(waiter, machine_limit=machine_limit, remote=remote)
    row = replace(
        row,
        limit=(machine_limit if row.limit is None and not row.own_limit else row.limit),
        in_use=None if remote else waiter.runner_occupied_capacity,
        shortfall=waiter.runner_capacity_shortfall,
        blockers=waiter.runner_capacity_blockers,
        eligible=waiter.runner_eligible is True,
    )
    if selection is not None and not remote and entry_was_evaluated(selection.entry):
        return _evaluated_facts(row, selection)
    if (
        waiter.runner_eligible is not None
        or waiter.runner_capacity_blockers
        or waiter.runner_admission_limit is not None
    ):
        return row
    # Nothing judged this waiter, so the hold its last poll recorded still counts.
    hold = _recorded_hold(waiter, now)
    return replace(row, blockers=(hold,) if hold is not None else ())


def _evaluated_facts(
    row: QueueReasonFacts, selection: RunnerQueueSelection
) -> QueueReasonFacts:
    """Return the ladder's facts, with only what *row* can safely add to them.

    A row can lag the ladder by one report. What it says about a share then belongs
    to another machine limit, so a share takes nothing from a row that differs.
    """
    entry = selection.entry
    ladder_limit = usable_limit(selection.effective_limit)
    facts = entry_reason_facts(
        entry, machine_limit=ladder_limit, in_use=selection.occupied_capacity
    )
    if facts.share is None and ladder_limit is None:
        facts = entry_reason_facts(
            entry,
            machine_limit=row.machine_limit,
            in_use=selection.occupied_capacity,
        )
    if row.weight is None:
        # Rust judged a default weight, so an amount raised to fit it means nothing.
        facts = replace(
            facts, weight=None, limit=None if facts.share is not None else facts.limit
        )
    # Both can lack a limit of their own, and then they share the machine's.
    row_agrees = (facts.capacity, facts.share) == (row.capacity, row.share) and (
        facts.share is None or facts.machine_limit == row.machine_limit
    )
    if row_agrees and facts.own_limit:
        facts = replace(facts, role=row.role)
    # A level stays the same while its number moves, so a late row still names it.
    facts = replace(facts, urgency=row.urgency, profile=row.profile)
    limit, shortfall = facts.limit, facts.shortfall
    if (
        limit is None
        and facts.weight is not None
        and (facts.share is not None or facts.role is not None)
    ):
        from sase.macro.queue_directive import queue_admission_limit

        limit = queue_admission_limit(
            capacity=facts.capacity,
            explicit=facts.capacity is not None,
            multiplier=None if facts.share is None else entry.capacity_multiplier,
            weight=facts.weight,
            effective_limit=facts.machine_limit,
            from_role=facts.role is not None,
        )
    if row_agrees:
        limit = row.limit if limit is None else limit
        shortfall = row.shortfall if shortfall is None else shortfall
    return replace(facts, limit=limit, shortfall=shortfall)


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
    hides_settings = hides_queue_settings(agent)
    remote = remote_machine(agent)
    machine_limit = queue_machine_limit(agent)

    def settings_of(
        row: Agent, verb: str, *, finished: bool = False, charged: float | None = None
    ) -> list[Text]:
        role_fields = own_role_queue_fields(row)
        priority = row.wait_priority if row.wait_priority_explicit else None
        if priority is None and role_fields is not None and "priority" in role_fields:
            priority = role_fields["priority"]
        facts = row_limit_facts(
            row,
            machine_limit=machine_limit,
            remote=remote is not None,
        )
        if row.capacity_state == "riding_claim":
            # It never asked for units, so no admission raised or cut its limit.
            facts = replace(facts, limit=None)
        parts = _setting_parts(
            facts,
            verb,
            remote=remote,
            finished=finished,
            priority=priority,
            charged=charged,
        )
        level = _level_beside_limit(row, facts)
        return parts if level is None else [*parts, urgency_text(level)]

    if bucket in FINISHED_BUCKETS:
        if hides_settings:
            return []
        return settings_of(wait_display_agent(agent), "needed", finished=True)
    settings_row = None if hides_settings else queue_settings_row(agent)

    charge = None if remote is not None else _charge_text(agent, bucket, machine_limit)
    if charge is None:
        if settings_row is None:
            return []
        verb = "requested" if remote is not None and bucket != "Waiting" else "needs"
        return settings_of(settings_row, verb)

    if settings_row is None:
        return [charge]
    settings = settings_of(
        settings_row,
        "requested",
        charged=agent.capacity_charged if agent.capacity_state == "holding" else None,
    )
    requested = [
        part
        for part in settings
        if part.plain.startswith("requested ")
        # A turn that shares its session's units asked for none.
        and not (agent.is_child_row and agent.capacity_state == "riding_claim")
    ]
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


def _setting_parts(
    facts: QueueReasonFacts,
    verb: str,
    *,
    remote: str | None,
    finished: bool = False,
    priority: int | None = None,
    charged: float | None = None,
) -> list[Text]:
    """Return only what was set: units, own limit, and priority.

    A request equal to *charged* is left out, since the charge already says it.
    """
    parts: list[Text] = []
    weight = facts.weight
    if (
        weight is not None
        and format_queue_weight_badge_value(weight, explicit=facts.weight_explicit)
        is not None
        and (charged is None or format_amount(weight) != format_amount(charged))
    ):
        text = Text(f"{verb} ", style=QUEUE_WORD_STYLE)
        text.append(format_amount(weight), style=QUEUE_WEIGHT_BADGE_NUMBER_STYLE)
        text.append(format_units(weight).removeprefix(format_amount(weight)))
        parts.append(text)
    limit = own_limit_text(facts, remote=remote, finished=finished)
    if limit is not None:
        parts.append(limit)
    if priority is not None:
        parts.append(Text(f"priority {priority}", style=QUEUE_WORD_STYLE))
    return parts
