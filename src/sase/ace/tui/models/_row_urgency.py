"""What an agent's urgency level means for the turn that its row shows.

An agent saves only its level. The capacity refresh works the rest out off the UI
thread and puts it on the row, so that no screen reads the configuration to draw.

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sase.agent.status_buckets import agent_status_bucket
from sase.core.runner_slots import AGENT_ROLE_KEY, DEFAULT_QUEUE_WEIGHT
from sase.core.runner_slots.role_grant import (
    ROLE_GRANT_KEY,
    held_role_grant,
    queued_role_grant,
)
from sase.core.runner_slots.urgency import (
    URGENCY_JOB,
    URGENCY_LEVEL_KEY,
    URGENCY_SOURCE_KEY,
    display_urgency_state,
    turn_covering_level,
)

from ._queue_budget import FINISHED_BUCKETS, has_queue_limit, turn_role
from .agent import Agent


@dataclass(frozen=True, slots=True)
class RowUrgency:
    """One row's level, as the last capacity refresh looked it up.

    ``covers_turn`` is false when the level is only for later turns, such as a
    planner's coder. ``limit`` is what the level gives a running turn now. A queued
    one has its limit in the queue fields.
    """

    level: int
    profile: str | None = None
    covers_turn: bool = True
    limit: float | None = None


def row_urgency(row: Agent) -> RowUrgency | None:
    """Return what is known about *row*'s level, unless the level has changed."""
    view = row.urgency_view
    level = row.queue_capacity_urgency
    if level is None:
        level = row.urgency_level
    return view if view is not None and view.level == level else None


def level_in_place_of_limit(row: Agent) -> int | None:
    """Return the level that *row*'s badge names, or ``None``.

    That is the level whose limit a queued turn waits under, or one that somebody
    typed. A job's level and the default one say nothing about a turn that runs.
    """
    if (
        row.queue_capacity_urgency is not None
        and agent_status_bucket(row) not in FINISHED_BUCKETS
    ):
        return row.queue_capacity_urgency
    return row.urgency_level if row.urgency_source != URGENCY_JOB else None


def shows_queue_budget(row: Agent) -> bool:
    """Return whether *row* has a limit or a level that its badge can show."""
    return has_queue_limit(row) or level_in_place_of_limit(row) is not None


def rows_urgency_state(rows: Iterable[Agent]) -> dict[str, Any] | None:
    """Return this machine's levels and current profile when a row needs them.

    This reads files, so it must not run on the UI thread.
    """
    return display_urgency_state() if any(map(_needs_state, rows)) else None


def attach_row_urgency(rows: Iterable[Agent], machine_limit: float) -> None:
    """Look up the level of each row that still has a turn to cover."""
    targets: dict[int, Agent] = {}
    for row in rows:
        for target in (row, row.wait_display_source):
            if target is not None and target.fleet_origin_alias is None:
                targets[id(target)] = target
    state = rows_urgency_state(targets.values())
    for row in targets.values():
        row.urgency_view = (
            _look_up(row, state, machine_limit) if _needs_state(row) else None
        )


def _needs_state(row: Agent) -> bool:
    return (
        (row.queue_capacity_urgency is not None or row.urgency_level is not None)
        and row.fleet_origin_alias is None
        and agent_status_bucket(row) not in FINISHED_BUCKETS
    )


def _look_up(
    row: Agent, state: dict[str, Any] | None, machine_limit: float
) -> RowUrgency:
    profile = None if state is None else state["profile"]
    if row.queue_capacity_urgency is not None:
        return RowUrgency(row.queue_capacity_urgency, profile)
    assert row.urgency_level is not None
    covers = state is None or _covers_turn(row, state)
    limit = None
    if state is not None and covers and not has_queue_limit(row):
        limit = level_limits(row, state, machine_limit).get(row.urgency_level)
    return RowUrgency(row.urgency_level, profile, covers, limit)


def _covers_turn(row: Agent, state: dict[str, Any]) -> bool:
    """Return whether the saved level counts for *row*'s own turn."""
    assert row.urgency_level is not None
    if all(level["level"] != row.urgency_level for level in state["table"]["levels"]):
        # It was removed from the configuration, and the row still names it.
        return True
    return level_covers_row(row, row.urgency_level, state)


def level_covers_row(row: Agent, level: int, state: dict[str, Any]) -> bool:
    """Return whether *level*, once saved, would count for *row*'s own turn."""
    role = turn_role(row)
    meta = {
        URGENCY_LEVEL_KEY: level,
        URGENCY_SOURCE_KEY: row.urgency_source,
        ROLE_GRANT_KEY: row.role_grant,
        AGENT_ROLE_KEY: role,
    }
    borrowed = held_role_grant(meta) or queued_role_grant(meta)
    covering = turn_covering_level(
        meta, state["table"], role=role, borrowed=borrowed is not None
    )
    return covering == level


def level_limits(
    row: Agent, state: dict[str, Any], machine_limit: float
) -> dict[int, float]:
    """Return the limit that each level gives an agent of *row*'s weight now."""
    from sase.core.rust import require_rust_binding

    if machine_limit <= 0 or row.queue_weight_invalid:
        return {}
    weight = DEFAULT_QUEUE_WEIGHT if row.queue_weight is None else row.queue_weight
    found = require_rust_binding("urgency_limits")(
        {"urgency": state, "effective_limit": machine_limit, "weight": weight}
    )
    return {item["level"]: float(item["limit"]) for item in found}


__all__ = [
    "RowUrgency",
    "attach_row_urgency",
    "level_covers_row",
    "level_in_place_of_limit",
    "level_limits",
    "row_urgency",
    "rows_urgency_state",
    "shows_queue_budget",
]
