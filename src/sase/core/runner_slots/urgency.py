"""This machine's urgency levels, and the profile that applies now.

An agent saves only its level, such as 2, and who set it. What the level gives
is looked up at every queue check, so that an edit of the configuration, a
change of profile and the clock all reach the agents that already wait. The
Rust core owns every rule. This module reads the configuration for it, and
keeps what an agent saves in one place.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from sase.core.rust import require_rust_binding

from .role_capacity import TYPED_CAPACITY_KEYS
from .role_grant import queued_role_grant, without_role_grant

log = logging.getLogger(__name__)

URGENCY_LEVEL_KEY = "urgency_level"
URGENCY_SOURCE_KEY = "urgency_source"
#: The level, or its absence, was picked for a turn that already existed. The
#: turn's runner then takes it from the file, and not from its own memory.
URGENCY_PICKED_KEY = "urgency_picked"

#: Someone typed the level, or a scheduled job started the session.
URGENCY_TYPED = "typed"
URGENCY_JOB = "job"

#: The ``waiting.json`` keys that say which values a waiter's level supplied.
URGENCY_CAPACITY_KEY = "urgency_capacity"
URGENCY_PRIORITY_KEY = "urgency_priority"


@dataclass(frozen=True)
class _UrgencyConfig:
    """The machine's ``urgency`` block. With any problem there is no table."""

    table: dict[str, Any] | None = None
    problems: tuple[str, ...] = ()


def urgency_config() -> _UrgencyConfig:
    """Return the block as the user and machine configuration has it now."""
    from sase.config.core import config_source_identity

    return _config_for_sources(config_source_identity())


@lru_cache(maxsize=8)
def _config_for_sources(_sources: tuple[Any, ...]) -> _UrgencyConfig:
    """Read the block again only when a configuration file changed."""
    problems = _unreadable_sources()
    block: object = None
    try:
        block = _urgency_block()
    except Exception as exc:  # noqa: BLE001 - any failure leaves the block unknown.
        problems.append(f"the configuration cannot be read: {exc}")
    result = require_rust_binding("read_urgency_config")(block)
    table = result.get("table")
    problems += [
        f"{problem['path']}: {problem['message']}" for problem in result["problems"]
    ]
    if table and table.get("profiles"):
        try:
            _pick_profile(table, None, time.time())
        except ValueError as exc:
            problems.append(f"timezone: {exc}")
    if problems:
        log.warning("Ignoring the urgency levels: %s", "; ".join(problems))
        return _UrgencyConfig(problems=tuple(problems))
    return _UrgencyConfig(table=table if table and table.get("levels") else None)


def _urgency_block() -> object:
    from sase.config.core import load_merged_config_for_local_path

    # No project path: a project's own block never counts.
    return load_merged_config_for_local_path(None).get("urgency")


def _unreadable_sources() -> list[str]:
    """Name the configuration files that exist and do not parse.

    The merged configuration leaves such a file out. Its levels would then look
    removed, which would free every agent that they hold back.
    """
    from sase.config import core
    from sase.config._owner import selected_overlay_paths
    from sase.config.layers import load_yaml_file_with_metadata

    return [
        f"{path} cannot be read: {error}"
        for path in (core.CONFIG_DIR / "sase.yml", *selected_overlay_paths())
        if (error := load_yaml_file_with_metadata(path)[2]) is not None
    ]


def _timezone_name() -> str:
    """Return the configured zone's IANA name, which the core needs."""
    from datetime import datetime

    from sase.core.time import get_timezone

    zone = get_timezone()
    name = getattr(zone, "key", None)
    if isinstance(name, str) and name:
        return name
    offset = datetime.now(zone).utcoffset()
    hours = 0.0 if offset is None else offset.total_seconds() / 3600
    if hours.is_integer():
        # These names count the hours west of Greenwich.
        return f"Etc/GMT{-int(hours):+d}" if hours else "Etc/GMT"
    return str(zone)


def _pick_profile(
    table: Mapping[str, Any], choice: object, now: float
) -> dict[str, Any]:
    return dict(
        require_rust_binding("pick_urgency_profile")(
            {
                "table": dict(table),
                "choice": choice,
                "timezone": _timezone_name(),
                "now": now,
            }
        )
    )


def urgency_state(
    table: Mapping[str, Any] | None = None, *, now: float | None = None
) -> dict[str, Any] | None:
    """Return the table and the profile to look every level up in.

    ``None`` means that no usable levels are configured. Raises when the saved
    choice of a profile cannot be read.
    """
    from sase.core.paths import sase_home

    if table is None:
        table = urgency_config().table
    if table is None:
        return None
    moment = time.time() if now is None else now
    choice = (
        require_rust_binding("urgency_choice_get")(str(sase_home()), moment)
        if table.get("profiles")
        else None
    )
    return {
        "table": dict(table),
        "profile": _pick_profile(table, choice, moment)["profile"],
    }


def display_urgency_state() -> dict[str, Any] | None:
    """Return :func:`urgency_state`, or ``None`` when it cannot be read.

    Without it, the core shows each waiter's last saved limit.
    """
    try:
        return urgency_state()
    except Exception as exc:  # noqa: BLE001 - a screen must not fail on this.
        log.warning("Cannot read the urgency profile: %s", exc)
        return None


def set_urgency_profile(
    profile: str,
    *,
    source: str,
    until: float | None = None,
    pinned: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    """Choose *profile*, and wake the waiting agents.

    The choice ends when the schedule next changes, at *until*, or never when
    it is *pinned*. Raises ``ValueError`` for a profile that does not exist.
    """
    from sase.core.paths import sase_home

    from ._signal import notify_runner_slot_state_changed

    config = urgency_config()
    if config.problems:
        raise ValueError(problem_text(config))
    if config.table is None:
        raise ValueError(
            "No urgency levels are configured. Add them under urgency.levels."
        )
    choice = require_rust_binding("urgency_choice_set")(
        str(sase_home()),
        {
            "table": config.table,
            "profile": profile,
            "until": until,
            "pinned": pinned,
            "timezone": _timezone_name(),
            "source": source,
            "now": time.time() if now is None else now,
        },
    )
    notify_runner_slot_state_changed()
    return dict(choice)


def clear_urgency_profile() -> bool:
    """Go back to the schedule, and wake the waiting agents."""
    from sase.core.paths import sase_home

    from ._signal import notify_runner_slot_state_changed

    cleared = bool(require_rust_binding("urgency_choice_clear")(str(sase_home())))
    if cleared:
        notify_runner_slot_state_changed()
    return cleared


def problem_text(config: _UrgencyConfig) -> str:
    """Say what is wrong with the block, in one sentence per problem."""
    return "The `urgency` block in sase.yml has a problem. " + " ".join(
        problem if problem.endswith(".") else f"{problem}."
        for problem in config.problems
    )


def profile_label(name: str) -> str:
    """Return how screens write a profile's name: ``Active`` for ``active``."""
    words = name.replace("_", " ").replace("-", " ")
    return words[:1].upper() + words[1:]


def valid_level(value: object) -> int | None:
    """Return *value* when it can name a level."""
    return value if type(value) is int and value >= 0 else None


def configured_job_level(table: Mapping[str, Any] | None = None) -> int | None:
    """Return this machine's configured ``urgency.job_level``, if usable."""
    if table is None:
        table = urgency_config().table
    if table is None:
        return None
    return valid_level(table.get("job_level"))


def job_urgency_level(
    typed: int | None = None,
    *,
    table: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the saved level and ``job`` source for a job-proposed launch.

    A level typed in the proposal's own prompt wins over ``urgency.job_level``,
    keeping the ``job`` source so every turn of the session is covered.
    """
    level = valid_level(typed)
    if level is None:
        level = configured_job_level(table)
    if level is None:
        return {}
    return {
        URGENCY_LEVEL_KEY: level,
        URGENCY_SOURCE_KEY: URGENCY_JOB,
    }


def read_urgency_level(meta: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return *meta*'s saved level and source, or nothing when it has none."""
    level = None if meta is None else valid_level(meta.get(URGENCY_LEVEL_KEY))
    if meta is None or level is None:
        return {}
    source = meta.get(URGENCY_SOURCE_KEY)
    return {
        URGENCY_LEVEL_KEY: level,
        URGENCY_SOURCE_KEY: URGENCY_JOB if source == URGENCY_JOB else URGENCY_TYPED,
    }


def launchable_urgency(meta: Mapping[str, Any] | None) -> int | None:
    """Return *meta*'s saved level when a new launch can still name it.

    A launch refuses a level that this machine does not define, so a prompt or a
    command that is written from a saved record must leave such a level out.
    """
    level = read_urgency_level(meta).get(URGENCY_LEVEL_KEY)
    if level is None or _table_level(urgency_config().table, level) is None:
        return None
    return int(level)


def _table_level(table: Mapping[str, Any] | None, level: int) -> dict[str, Any] | None:
    levels = () if table is None else table["levels"]
    return next((item for item in levels if item["level"] == level), None)


@dataclass(frozen=True)
class UrgencyLevelView:
    """One level as a person reads it, with what it gives right now."""

    level: int
    description: str
    #: The limit in units, or ``None`` while it cannot be worked out.
    limit: float | None = None

    @property
    def name(self) -> str:
        return f"U{self.level}"

    def __str__(self) -> str:
        """Return such as ``U3 · Normal work · 24 units``."""
        parts = [self.name, self.description.rstrip(".")]
        if self.limit is not None:
            parts.append(f"{self.limit:g} units")
        return " · ".join(parts)


def urgency_level_views(
    machine_limit: float | None,
    *,
    weight: float = 0.0,
    state: Mapping[str, Any] | None = None,
) -> tuple[UrgencyLevelView, ...]:
    """Return this machine's levels for an agent of *weight*, for display only.

    *state* is an earlier :func:`display_urgency_state`, for a caller that must not
    read files.
    """
    state = display_urgency_state() if state is None else dict(state)
    if state is None:
        return ()
    limits: dict[int, float] = {}
    if machine_limit is not None:
        limits = {
            row["level"]: float(row["limit"])
            for row in require_rust_binding("urgency_limits")(
                {
                    "urgency": state,
                    "effective_limit": float(machine_limit),
                    "weight": float(weight),
                }
            )
        }
    return tuple(
        UrgencyLevelView(item["level"], item["description"], limits.get(item["level"]))
        for item in state["table"]["levels"]
    )


def turn_urgency_level(
    typed: int | None, before: Mapping[str, Any] | None
) -> dict[str, Any]:
    """Return what a turn saves: its own ``%urgency``, or the turn before's.

    A level typed into a session that a job started still covers every turn of
    it, planners too, so the source stays the job.
    """
    saved = read_urgency_level(before)
    if typed is None:
        return saved
    return {
        URGENCY_LEVEL_KEY: typed,
        URGENCY_SOURCE_KEY: saved.get(URGENCY_SOURCE_KEY, URGENCY_TYPED),
    }


def picked_urgency(live: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Return the level fields that somebody picked for the turn in *live*.

    The fields are empty when they removed its level. ``None`` means that nobody
    edited the level of this turn.
    """
    if live is None or live.get(URGENCY_PICKED_KEY) is not True:
        return None
    return {**read_urgency_level(live), URGENCY_PICKED_KEY: True}


def overlay_picked_urgency(
    meta: MutableMapping[str, Any], live: Mapping[str, Any] | None
) -> dict[str, Any] | None:
    """Put an edit of the level in *live* over a runner's older *meta*.

    A picked level replaced the limit and the priority that were typed for the
    turn, so those follow *live* as well. Returns what was picked, if anything.
    """
    picked = picked_urgency(live)
    if picked is None or live is None:
        return None
    for key in (URGENCY_LEVEL_KEY, URGENCY_SOURCE_KEY):
        meta.pop(key, None)
    meta.update(picked)
    if URGENCY_LEVEL_KEY in picked:
        for key in (*TYPED_CAPACITY_KEYS, "wait_priority"):
            if key in live:
                meta[key] = live[key]
            else:
                meta.pop(key, None)
    return picked


def turn_covering_level(
    meta: Mapping[str, Any],
    table: Mapping[str, Any] | None,
    *,
    role: str | None,
    borrowed: bool = False,
) -> int | None:
    """Return the level that covers the turn in *meta*, its own or the default."""
    from ._turn_queue_weight import resolve_turn_queue_weight

    return resolve_turn_queue_weight(
        predecessor=None,
        turn_role=role,
        borrowed_role=borrowed,
        urgency=turn_urgency(
            meta, table, base_role=without_role_grant(meta).get("agent_role")
        ),
    ).urgency_level


def turn_urgency(
    meta: Mapping[str, Any] | None,
    table: Mapping[str, Any] | None,
    *,
    holds_others: bool = False,
    base_role: str | None = None,
) -> dict[str, Any] | None:
    """Return what ``resolve_turn_queue_weight`` asks about *meta*'s level.

    *base_role* is the role that a running turn has while it asks for another.
    One that waits in the queue for a role has it in its grant.
    """
    if table is None:
        return None
    saved = read_urgency_level(meta)
    grant = queued_role_grant(meta)
    return {
        "table": dict(table),
        "level": saved.get(URGENCY_LEVEL_KEY),
        "source": saved.get(URGENCY_SOURCE_KEY),
        "base_role": base_role if grant is None else grant.get("base_role"),
        "holds_others": holds_others,
    }


__all__ = [
    "UrgencyLevelView",
    "URGENCY_CAPACITY_KEY",
    "URGENCY_JOB",
    "URGENCY_LEVEL_KEY",
    "URGENCY_PICKED_KEY",
    "URGENCY_PRIORITY_KEY",
    "URGENCY_SOURCE_KEY",
    "URGENCY_TYPED",
    "clear_urgency_profile",
    "configured_job_level",
    "display_urgency_state",
    "job_urgency_level",
    "launchable_urgency",
    "overlay_picked_urgency",
    "picked_urgency",
    "problem_text",
    "profile_label",
    "read_urgency_level",
    "set_urgency_profile",
    "turn_covering_level",
    "turn_urgency",
    "turn_urgency_level",
    "urgency_config",
    "urgency_level_views",
    "urgency_state",
    "valid_level",
]
