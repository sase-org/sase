"""What a queued turn takes from its urgency level, and what its marker keeps.

``waiting.json`` names the level and says which values came from it. The limit
and the priority beside them are only the last ones that a check worked out.
They apply while the level cannot be looked up, so that a broken configuration
frees nobody.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, NamedTuple

from sase.axe.agent_meta import read_live_agent_meta
from sase.core.runner_slots import TurnQueueWeight
from sase.core.runner_slots.urgency import (
    URGENCY_CAPACITY_KEY,
    URGENCY_LEVEL_KEY,
    URGENCY_PRIORITY_KEY,
    overlay_picked_urgency,
    valid_level,
)

_FROM_URGENCY = "urgency"


@dataclass(frozen=True)
class _FollowedLevel:
    """The level of a queued turn, and the values that it may supply."""

    level: int | None = None
    sets_capacity: bool = False
    #: The level's priority, when it has one that may apply.
    priority: int | None = None

    def fields(self, *, capacity: bool, priority: bool) -> dict[str, Any]:
        """Return the record fields of the values that the level did supply."""
        if self.level is None or not (capacity or priority):
            return {}
        return {
            URGENCY_LEVEL_KEY: self.level,
            **({URGENCY_CAPACITY_KEY: True} if capacity else {}),
            **({URGENCY_PRIORITY_KEY: True} if priority else {}),
        }


class _LevelLimit(NamedTuple):
    """A level's limit in the fields that a queue record holds."""

    capacity: int | None = None
    explicit: bool = False
    multiplier: float | None = None
    from_role: bool = False


class _TypedQueueFields(NamedTuple):
    """The limit and the priority that were typed for the turn that waits."""

    threshold: int | None
    multiplier: float | None
    priority: int | None


def take_picked_level(
    artifacts_dir: str, agent_meta: dict[str, Any] | None
) -> _TypedQueueFields | None:
    """Take a level that was picked for this turn while it waited.

    Its runner keeps its metadata in memory, so each check looks for an edit in the
    file. A picked level replaces the limit and the priority that the prompt or a
    role line gave this turn. Returns what was typed since, or ``None`` when no level
    was picked.
    """
    if agent_meta is None:
        return None
    live = read_live_agent_meta(artifacts_dir)
    picked = overlay_picked_urgency(agent_meta, live)
    if picked is None or URGENCY_LEVEL_KEY not in picked:
        return None
    capacity = live.get("queue_capacity")
    return _TypedQueueFields(
        capacity if live.get("queue_capacity_explicit") is True else None,
        live.get("queue_capacity_multiplier"),
        valid_level(live.get("wait_priority")),
    )


def followed_level(
    defaults: TurnQueueWeight | None,
    line: TurnQueueWeight | None,
    waiting_data: Mapping[str, Any] | None,
    *,
    config_broken: bool,
) -> _FollowedLevel:
    """Return the level that covers this turn.

    *defaults* is the lookup without the session's role lines, and *line* the one
    with them. With a broken configuration neither knows any level, and an agent
    that already waits stays on the one in its marker.
    """
    if config_broken and waiting_data and "slot_requested_at" in waiting_data:
        level = valid_level(waiting_data.get(URGENCY_LEVEL_KEY))
        if level is not None:
            priority = waiting_data.get("wait_priority")
            return _FollowedLevel(
                level,
                waiting_data.get(URGENCY_CAPACITY_KEY) is True,
                valid_level(priority)
                if waiting_data.get(URGENCY_PRIORITY_KEY) is True
                else None,
            )
    if defaults is None or line is None:
        return _FollowedLevel()
    return _FollowedLevel(
        defaults.urgency_level,
        defaults.capacity_source == _FROM_URGENCY,
        line.priority if line.priority_source == _FROM_URGENCY else None,
    )


def saved_level_limit(waiting_data: Mapping[str, Any] | None) -> _LevelLimit:
    """Return the limit that the last check worked out from the turn's level."""
    from sase.macro.queue_directive import resolve_authored_queue_capacity_multiplier

    if not waiting_data or waiting_data.get(URGENCY_CAPACITY_KEY) is not True:
        return _LevelLimit()
    from_role = waiting_data.get("queue_capacity_from_role") is True
    capacity = waiting_data.get("queue_capacity")
    if waiting_data.get("queue_capacity_explicit") is True and type(capacity) is int:
        return _LevelLimit(capacity, True, None, from_role)
    return _LevelLimit(
        multiplier=resolve_authored_queue_capacity_multiplier(waiting_data),
        from_role=from_role,
    )


def checked_level_limit(
    snapshot: Mapping[str, Any], artifacts_dir: str
) -> _LevelLimit | None:
    """Return the limit that this check worked out, to save on the marker."""
    waiter = next(
        (
            waiter
            for waiter in snapshot.get("waiters") or ()
            if waiter.get("artifact_dir") == artifacts_dir
        ),
        None,
    )
    if waiter is None:
        return None
    capacity = waiter.get("queue_capacity")
    return _LevelLimit(
        capacity,
        capacity is not None,
        waiter.get("queue_capacity_multiplier"),
        waiter.get("urgency_capacity_bounded") is True,
    )


__all__ = [
    "checked_level_limit",
    "followed_level",
    "saved_level_limit",
]
