"""Pure in-memory rendering for runner-slot queue context."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from rich.cells import cell_len
from rich.text import Text

from sase.agent.status_buckets import QUEUED_STATUS_COLOR
from sase.core.runner_slots import DEFAULT_WAIT_PRIORITY
from sase.core.time import local_now

from ...models._queue_budget import usable_limit
from ...models.agent import Agent, wait_display_agent
from ...models.agent_runner_slots import (
    RunnerCapacitySnapshot,
    RunnerQueueEntry,
    format_queue_weight_badge_value,
)
from ...models.agent_time import queued_for_label
from .._agent_list_styling import _AGENT_NAME_ANNOTATION_STYLE
from .._queue_weight_badge import (
    append_queue_capacity_badge,
    append_queue_weight_badge,
    queue_budget_badge,
)
from ._helpers import append_section_heading
from ._queue_reason import (
    entry_has_own_limit,
    entry_reason_facts,
    format_amount,
    format_units,
    queue_reason,
)

_QUEUE_RULE = "━" * 50
_QUEUE_SECTION_ID = "queue"
_QUEUE_NAME_WIDTH = 18
_BLOCKED_COLOR = "#AF87FF"


@dataclass(frozen=True, slots=True)
class RunnerQueueSelection:
    """Selected waiter's immutable position and admission context.

    ``queue`` holds only waiters whose rows are loaded, so ``index`` finds the
    selected entry while ``rank`` and ``total`` count every waiter. ``now`` is the
    one render time behind every age that is drawn from this selection.
    """

    queue: tuple[RunnerQueueEntry, ...]
    index: int
    total: int
    blocked_count: int | None
    occupied_capacity: float | None
    effective_limit: float
    now: datetime

    @property
    def entry(self) -> RunnerQueueEntry:
        return self.queue[self.index]

    @property
    def rank(self) -> int:
        return _entry_rank(self.queue, self.index)


@dataclass(frozen=True, slots=True)
class _QueueWindowRow:
    rank: int | None = None
    entry: RunnerQueueEntry | None = None
    hidden_count: int = 0


def runner_queue_selection(
    agent: Agent,
    capacity: RunnerCapacitySnapshot | None,
) -> RunnerQueueSelection | None:
    """Resolve *agent* against the one preordered queue used for its rank."""
    wait_agent = wait_display_agent(agent)
    if capacity is None or wait_agent.runner_slot_queue_position is None:
        return None
    selected_index = next(
        (
            index
            for index, entry in enumerate(capacity.queue)
            if entry.identity == wait_agent.identity
        ),
        None,
    )
    if selected_index is None:
        return None
    return RunnerQueueSelection(
        queue=capacity.queue,
        index=selected_index,
        total=max(
            capacity.queued_count,
            len(capacity.queue),
            _entry_rank(capacity.queue, len(capacity.queue) - 1),
        ),
        blocked_count=capacity.blocked_count,
        occupied_capacity=capacity.occupied_capacity,
        effective_limit=capacity.effective_limit,
        now=local_now(),
    )


def _entry_rank(queue: tuple[RunnerQueueEntry, ...], index: int) -> int:
    """Return the entry's place among all waiters, loaded or not."""
    return queue[index].queue_position or index + 1


def append_runner_queue_section(
    text: Text,
    selection: RunnerQueueSelection | None,
) -> None:
    """Append the selected waiter's bounded queue ladder, when available."""
    if selection is None:
        return

    queue = selection.queue
    text.append("\n")
    text.append(_QUEUE_RULE + "\n", style=f"bold {QUEUED_STATUS_COLOR}")
    heading = Text()
    heading.append("❖ ", style=f"bold {QUEUED_STATUS_COLOR}")
    heading.append(
        "QUEUE",
        style=f"bold {QUEUED_STATUS_COLOR} underline",
    )
    heading.append(f" · {selection.total} waiting", style="dim")
    if selection.blocked_count:
        heading.append(f" · {selection.blocked_count} blocked", style=_BLOCKED_COLOR)
    machine_limit = usable_limit(selection.effective_limit)
    if machine_limit is not None and selection.occupied_capacity is not None:
        heading.append(
            f" · {format_amount(selection.occupied_capacity)} of "
            f"{format_units(machine_limit)} in use",
            style="dim",
        )
    append_section_heading(text, heading, section_id=_QUEUE_SECTION_ID)

    capacity_width = max(
        (
            _queue_entry_capacity_badge_width(entry, selection.effective_limit)
            for entry in queue
            if entry.wait_runners_explicit or entry_has_own_limit(entry)
        ),
        default=0,
    )
    priority_width = max(
        (
            cell_len(f"p{entry.priority}")
            for entry in queue
            if entry.priority != DEFAULT_WAIT_PRIORITY
        ),
        default=0,
    )
    weight_width = max(
        (
            cell_len(f"w{weight}")
            for entry in queue
            if (
                weight := format_queue_weight_badge_value(
                    entry.requested_weight,
                    explicit=entry.requested_weight_explicit,
                )
            )
            is not None
        ),
        default=0,
    )
    for row in _queue_window(queue, selection.index, total=selection.total):
        if row.entry is None or row.rank is None:
            text.append(f"   … +{row.hidden_count} more\n", style="dim italic")
            continue
        _append_queue_entry(
            text,
            row.entry,
            rank=row.rank,
            selection=selection,
            capacity_width=capacity_width,
            priority_width=priority_width,
            weight_width=weight_width,
        )


def _queue_window(
    queue: tuple[RunnerQueueEntry, ...],
    selected_index: int,
    *,
    total: int,
) -> tuple[_QueueWindowRow, ...]:
    """Return the entries to draw, with a count in every gap between their ranks.

    A gap can hide entries that do not fit and waiters whose rows are not loaded.
    """
    visible = set(range(len(queue)))
    if len(queue) > 7:
        visible = {0}
        visible.update(
            range(
                max(0, selected_index - 2),
                min(len(queue), selected_index + 3),
            )
        )
    rows: list[_QueueWindowRow] = []
    previous_rank = 0
    for index in sorted(visible):
        rank = _entry_rank(queue, index)
        if rank - previous_rank > 1:
            rows.append(_QueueWindowRow(hidden_count=rank - previous_rank - 1))
        rows.append(_QueueWindowRow(rank=rank, entry=queue[index]))
        previous_rank = rank
    if total > previous_rank:
        rows.append(_QueueWindowRow(hidden_count=total - previous_rank))
    return tuple(rows)


def _append_queue_entry(
    text: Text,
    entry: RunnerQueueEntry,
    *,
    rank: int,
    selection: RunnerQueueSelection,
    capacity_width: int,
    priority_width: int,
    weight_width: int,
) -> None:
    effective_limit = selection.effective_limit
    rank_label = f"#{rank}"
    rank_width = cell_len(f"#{selection.total}")
    if entry is selection.entry:
        text.append(
            f" {rank_label.rjust(rank_width)} ",
            style=f"bold black on {QUEUED_STATUS_COLOR}",
        )
        name_style = f"bold {_AGENT_NAME_ANNOTATION_STYLE}"
    else:
        text.append("   ")
        if entry.parked:
            rank_style = _BLOCKED_COLOR
        elif rank < selection.rank:
            rank_style = QUEUED_STATUS_COLOR
        else:
            rank_style = "dim"
        text.append(rank_label.rjust(rank_width), style=rank_style)
        text.append(" ")
        name_style = (
            f"dim {_AGENT_NAME_ANNOTATION_STYLE}"
            if entry.parked
            else _AGENT_NAME_ANNOTATION_STYLE
        )

    name = Text(entry.presented_name, style=name_style)
    name.truncate(_QUEUE_NAME_WIDTH, overflow="ellipsis", pad=True)
    text.append_text(name)
    if weight_width:
        weight = format_queue_weight_badge_value(
            entry.requested_weight,
            explicit=entry.requested_weight_explicit,
        )
        if weight is None:
            text.append(" " * (weight_width + 1))
        else:
            text.append(" ")
            start = len(text)
            append_queue_weight_badge(
                text,
                entry.requested_weight,
                explicit=entry.requested_weight_explicit,
                pad=False,
            )
            text.append(" " * max(0, weight_width - (len(text) - start)))
    if capacity_width:
        text.append(" ")
        start = len(text)
        appended = append_queue_capacity_badge(
            text,
            entry.threshold,
            explicit=entry.wait_runners_explicit,
            effective_limit=effective_limit,
            pad=False,
            multiplier=entry.capacity_multiplier,
        )
        if appended:
            text.append(" " * max(0, capacity_width - (len(text) - start)))
        else:
            text.append(" " * capacity_width)
    if priority_width:
        text.append(" ")
        priority_label = (
            f"p{entry.priority}" if entry.priority != DEFAULT_WAIT_PRIORITY else ""
        )
        text.append(
            priority_label.ljust(priority_width),
            style="dim" if priority_label else None,
        )
    text.append(" ")
    text.append(
        _queue_duration(entry.slot_requested_at, selection.now),
        style="dim",
    )
    reason = queue_reason(
        entry_reason_facts(
            entry,
            machine_limit=usable_limit(effective_limit),
            in_use=selection.occupied_capacity,
        )
    )
    if reason is not None:
        text.append(" · ", style="dim")
        text.append(
            reason.short, style=f"dim {_BLOCKED_COLOR}" if entry.parked else "dim"
        )
    text.append("\n")


def _queue_duration(requested_at: str | None, now: datetime) -> str:
    return queued_for_label(requested_at, now=now) or "?"


def _queue_entry_capacity_badge_width(
    entry: RunnerQueueEntry, effective_limit: float
) -> int:
    badge = queue_budget_badge(
        entry.threshold,
        explicit=entry.wait_runners_explicit,
        effective_limit=effective_limit,
        multiplier=entry.capacity_multiplier,
    )
    return 0 if badge is None else cell_len(badge.plain)
