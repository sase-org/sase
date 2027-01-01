"""Choose whose queue budget a row shows, and the machine limit it scales with.

Agent rows, member lists, and the deck's ``Queue:`` field all ask here, so they
cannot disagree.

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

import math

from sase.agent.status_buckets import (
    PRE_RUN_WAIT_STATUSES,
    QUEUED_STATUS,
    agent_status_bucket,
)
from sase.macro.queue_directive import format_queue_capacity_multiplier

from ._agent_settled_turns import row_shows_settled_turn_label
from .agent import Agent, wait_display_agent
from .agent_session_members import (
    concrete_agent_session_turn_rows,
    current_agent_session_turn_row,
    is_sequential_agent_session_container,
    row_displays_live_monitor,
)

FINISHED_BUCKETS = frozenset({"Done", "Failed"})


def usable_limit(value: object) -> float | None:
    """Return a machine limit that can be named, or ``None``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number > 0.0 else None


def remote_machine(agent: Agent) -> str | None:
    """Return the other machine that *agent* or its waiting turn runs on."""
    return agent.fleet_origin_alias or wait_display_agent(agent).fleet_origin_alias


def queue_machine_limit(agent: Agent) -> float | None:
    """Return this machine's limit for a local row.

    A remote row has another limit, which its machine does not report.
    """
    if remote_machine(agent) is not None:
        return None
    limit = usable_limit(wait_display_agent(agent).runner_effective_limit)
    return limit if limit is not None else usable_limit(agent.runner_effective_limit)


def authored_queue_budget(row: Agent) -> tuple[int | None, float | None]:
    """Return the budget *row* set, as units or as a valid multiplier.

    Threshold restoration can add an implicit integer beside a multiplier. Only an
    integer that was itself set explicitly wins over the multiplier.
    """
    multiplier = row.queue_capacity_multiplier
    if multiplier is not None and format_queue_capacity_multiplier(multiplier) is None:
        multiplier = None
    capacity, waiting = row.queue_capacity, row.wait_runners
    if multiplier is not None:
        if capacity is not None and row.queue_capacity_explicit:
            return capacity, None
        if waiting is not None and row.wait_runners_explicit:
            return waiting, None
        return None, multiplier
    if row.queue_capacity_explicit or row.wait_runners_explicit:
        return (capacity if capacity is not None else waiting), None
    return None, None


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
        and not row_shows_settled_turn_label(waiter)
        and not row_displays_live_monitor(waiter)
    )


def queue_settings_row(agent: Agent, bucket: str) -> Agent | None:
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


def shown_queue_budget(
    agent: Agent,
) -> tuple[int | None, float | None, float | None]:
    """Return the units or multiplier *agent*'s row shows, and its machine limit."""
    row = _queue_budget_row(agent)
    capacity, multiplier = (None, None) if row is None else authored_queue_budget(row)
    return capacity, multiplier, queue_machine_limit(agent)


def _queue_budget_row(agent: Agent) -> Agent | None:
    """Return the row whose budget *agent*'s own row shows.

    A live session with a scaled budget follows the ``Queue:`` field to the turn that
    explains its units. ``None`` when no single turn does, since the starter's share
    would then be misleading. An integer budget stays the one the session started with.
    """
    waiter = wait_display_agent(agent)
    bucket = agent_status_bucket(agent)
    if (
        bucket in FINISHED_BUCKETS
        or not is_sequential_agent_session_container(agent)
        or row_is_queued(agent)
    ):
        return waiter
    chosen = queue_settings_row(agent, bucket)
    if any(
        row is not None and authored_queue_budget(row)[1] is not None
        for row in (waiter, chosen)
    ):
        return chosen
    return waiter
