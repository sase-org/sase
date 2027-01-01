"""Choose whose queue budget a row shows, and the machine limit it scales with.

Agent rows, member lists, and the deck's ``Queue:`` field all ask here, so they
cannot disagree.

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

import math
from typing import Any

from sase.agent.status_buckets import (
    PRE_RUN_WAIT_STATUSES,
    QUEUED_STATUS,
    agent_status_bucket,
)
from sase.core.runner_slots import DEFAULT_QUEUE_WEIGHT, WORKER_ROLE
from sase.core.runner_slots.queue_roles import read_queue_roles
from sase.core.runner_slots.role_grant import held_role_grant, queued_role_grant
from sase.macro.queue_directive import format_queue_capacity_multiplier
from sase.plan_chain import canonical_plan_chain_suffix

from ._agent_settled_turns import row_shows_settled_turn_label
from .agent import Agent, wait_display_agent
from .agent_session_members import (
    agent_row_is_in_flight,
    concrete_agent_session_turn_rows,
    gate_row_is_settled,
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


def role_limit_is_over(row: Agent) -> bool:
    """Return whether *row* finished under a limit that its role supplied."""
    return (
        row.queue_capacity_role is not None
        and agent_status_bucket(row) in FINISHED_BUCKETS
    )


def turn_role(row: Agent) -> str | None:
    """Return the role that *row*'s turn was given, as far as its record says."""
    if isinstance(row.agent_role, str) and row.agent_role:
        return row.agent_role
    if (
        row.agent_session_role == "code"
        or canonical_plan_chain_suffix(row.role_suffix) == "--code"
    ):
        return WORKER_ROLE
    return None


def own_role_queue_fields(row: Agent) -> dict[str, Any] | None:
    """Return what a ``%queue(..., role=...)`` line sets for *row*'s own role.

    A turn that borrowed its role never takes settings from a role line.
    """
    if not row.queue_roles:
        return None
    role = turn_role(row)
    if role is None or _borrows_role(row):
        return None
    return read_queue_roles({"queue_roles": row.queue_roles}).get(role) or None


def _borrows_role(row: Agent) -> bool:
    if not row.role_grant:
        return False
    meta = {"role_grant": row.role_grant}
    return held_role_grant(meta) is not None or queued_role_grant(meta) is not None


def _role_line_budget(row: Agent) -> tuple[int | None, float | None]:
    """Return the limit that a role line gives *row*, which counts as typed.

    A queued turn's marker already quotes the limit, so its silence means that an
    edit removed it. A limit from the role's settings means the same.
    """
    if row.queue_capacity_role is not None or row.slot_requested_at:
        return None, None
    fields = own_role_queue_fields(row)
    if fields is None or row_is_queued(row):
        return None, None
    return fields.get("queue_capacity"), fields.get("queue_capacity_multiplier")


def has_queue_limit(row: Agent) -> bool:
    """Return whether *row* has a limit, as units or as a multiplier."""
    return (
        row.queue_capacity_multiplier is not None
        or row.queue_capacity_explicit
        or row.wait_runners_explicit
        or _role_line_budget(row) != (None, None)
    )


def row_queue_budget(row: Agent) -> tuple[int | None, float | None]:
    """Return *row*'s own limit, as units or a multiplier.

    It was typed for the turn, set by a role line, or taken from the role's settings.

    A role's limit speaks for a turn that still runs or waits, so a finished row
    shows only a typed one.

    Threshold restoration can add an implicit integer beside a multiplier. Only an
    integer that was itself set explicitly wins over the multiplier.
    """
    if role_limit_is_over(row):
        return None, None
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
    return _role_line_budget(row)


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


def queue_settings_row(agent: Agent) -> Agent | None:
    """Return the row whose request and limit *agent*'s own row and field show.

    A live session speaks for its current turn, because its starter keeps the
    settings of a turn that is over. ``None`` when that turn has none of its own (a
    gate or a monitor), or when more than one turn could be meant. A clan row speaks
    for no single agent either.
    """
    if agent.is_clan_container:
        return None
    waiter = wait_display_agent(agent)
    if (
        not is_sequential_agent_session_container(agent)
        or agent_status_bucket(agent) in {*FINISHED_BUCKETS, "Waiting"}
        or row_is_queued(agent)
    ):
        return waiter
    rows = concrete_agent_session_turn_rows(agent)
    current = _current_turn(rows)
    if current is not None and (current.is_gate or current.is_monitor):
        return None
    turns = [
        turn
        for turn in rows
        if turn.identity != agent.identity and not turn.is_workflow_step_child
    ]
    later = next((turn for turn in turns if turn is current), None)
    if agent.capacity_state != "holding":
        # The session's first turn is the session row itself, or a step inside it.
        return later or (agent if current is not None or not turns else None)
    if later is not None and later.capacity_state != "riding_claim":
        later = None
    holders = [turn for turn in turns if turn.capacity_state == "holding"]
    if not holders:
        return later or agent
    # Claims that add up to the session's charge name no single turn.
    if len(holders) > 1 or holders[0].capacity_charged != agent.capacity_charged:
        return None
    # A turn that shares an earlier one's claim still runs under its own limit.
    return later or holders[0]


def _current_turn(rows: tuple[Agent, ...]) -> Agent | None:
    """Return the last turn that runs, or whose gate still waits for an answer."""
    return next(
        (
            row
            for row in reversed(rows)
            if agent_row_is_in_flight(row)
            or (row.is_gate and not gate_row_is_settled(row))
        ),
        None,
    )


def hides_queue_settings(agent: Agent) -> bool:
    """Return whether *agent*'s row and field leave its request and limit out.

    Gates, monitors, and named procs have none of their own, and a serial turn's
    stop counting once it is over.
    """
    return bool(
        agent.is_named_proc
        or agent.is_gate
        or agent.is_monitor
        or (
            agent.is_child_row
            and not agent.agent_session_parallel
            and (
                agent.is_workflow_step_child
                or agent_status_bucket(agent) in FINISHED_BUCKETS
            )
        )
    )


def known_row_charge(agent: Agent) -> float | None:
    """Return what a running row is charged, when its mark can say so."""
    if (
        agent.capacity_state != "holding"
        or agent.is_workflow_step_child
        or agent.is_named_proc
        or agent_status_bucket(agent) != "Running"
    ):
        return None
    return agent.capacity_charged


def requested_row_weight(request: Agent | None) -> float | None:
    """Return the units that the current turn asked for, 1 unless set."""
    if request is None or request.queue_weight_invalid:
        return None
    return (
        DEFAULT_QUEUE_WEIGHT if request.queue_weight is None else request.queue_weight
    )
