"""Capacity-record construction and runner-slot row predicates."""

from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path
from typing import Any

from collections.abc import Callable

from sase.agent.status_buckets import (
    CANCELED_STATUS,
    PRE_RUN_WAIT_STATUSES,
    agent_status_bucket,
)
from sase.core.agent_artifact_paths import parse_agent_artifact_path
from sase.core.agent_hold_facade import candidate_created_at_from_timestamp
from sase.core.process_identity import process_identity_matches
from sase.core.runner_slots import (
    DEFAULT_QUEUE_WEIGHT,
    capacity_session_keys_for_core,
    runner_slot_queue_display_key,
)

from .agent import Agent
from .agent_status import DISMISSABLE_STATUSES


def clan_container_lookup(
    agents: list[Agent],
) -> dict[tuple[str | None, str | None], Agent]:
    return {
        (agent.agent_clan, agent.agent_clan_generation): agent
        for agent in agents
        if agent.is_clan_container and agent.agent_clan
    }


def capacity_record_from_agent(
    agent: Agent,
    parsed_artifact_paths: dict[str, Any],
    *,
    clan_containers: dict[tuple[str | None, str | None], Agent] | None = None,
    is_pid_live: Callable[[int], bool] | None = None,
) -> dict[str, Any]:
    artifacts_dir = capacity_artifact_dir(agent)
    parsed = _parsed_artifact_path(agent, parsed_artifact_paths)
    membership = _tui_hold_membership_tribes(agent, clan_containers or {})
    from sase.core.agent_hold_identity import primary_hold_tribe

    container = (clan_containers or {}).get(
        (agent.agent_clan, agent.agent_clan_generation)
    )
    effective_clan = (
        agent.clan_tribe
        if agent.is_clan_container
        else (container.clan_tribe if container is not None else agent.clan_tribe)
    )
    has_done_marker = agent.stop_time is not None or agent.status in {
        "DONE",
        "FAILED",
        "FAILED (RETRIED)",
    }
    return {
        "artifact_dir": artifacts_dir,
        "project_name": project_name(agent, parsed),
        "workflow_dir_name": _workflow_dir_name(agent, parsed),
        "timestamp": _capacity_timestamp(agent),
        "agent_name": agent.agent_name,
        "workflow": agent.workflow,
        "clan": agent.agent_clan,
        "tribe": primary_hold_tribe(
            membership, preferred=(agent.tribe, effective_clan)
        ),
        "tribes": list(membership),
        "created_at": candidate_created_at_from_timestamp(_capacity_timestamp(agent)),
        "has_agent_meta": not (agent.is_clan_container or agent.is_named_proc),
        "has_done_marker": has_done_marker,
        "appears_as_agent": _appears_as_agent(agent),
        "live": _capacity_record_is_live(
            agent, has_done_marker=has_done_marker, is_pid_live=is_pid_live
        ),
        "pending_question": agent.runner_slot_yielded,
        "pid": agent.pid,
        "run_started_at": _capacity_run_started_at(agent),
        "parent_timestamp": agent.parent_timestamp,
        "runner_claim_owner_key": agent.runner_claim_owner_key,
        **capacity_session_keys_for_core(
            agent_session=_capacity_agent_session(agent),
            agent_session_role=agent.agent_session_role,
            agent_session_parallel=agent.agent_session_parallel,
            turn_kind=_agent_session_turn_kind(agent),
            turn_id=_agent_session_turn_id(agent),
            turn_state=_agent_session_turn_state(agent),
        ),
        "queue_weight": None
        if agent.queue_weight_invalid
        else finite_float(agent.queue_weight),
        "queue_weight_explicit": agent.queue_weight_explicit,
        "queue_weight_invalid": agent.queue_weight_invalid,
        "slot_requested_at": agent.slot_requested_at
        if is_live_slot_waiter(agent)
        else None,
        "queue_capacity": nonnegative_int(
            agent.queue_capacity
            if agent.queue_capacity is not None
            else agent.wait_runners
        ),
        "queue_capacity_multiplier": _finite_positive_float(
            agent.queue_capacity_multiplier
        ),
        "queue_capacity_explicit": (
            agent.queue_capacity_explicit or agent.wait_runners_explicit
        ),
        # Rust holds a role's limit to the machine limit, and a typed one not.
        **({"queue_capacity_from_role": True} if agent.queue_capacity_bounded else {}),
        **_urgency_fields(agent),
        "wait_priority": nonnegative_int(agent.wait_priority),
        "eligible_since": None,
    }


def _urgency_fields(agent: Agent) -> dict[str, Any]:
    """Name the level whose current limit and priority Rust should look up."""
    capacity, priority = agent.queue_capacity_urgency, agent.wait_priority_urgency
    level = capacity if capacity is not None else priority
    if level is None:
        return {}
    return {
        "urgency_level": level,
        "urgency_capacity": capacity is not None,
        "urgency_priority": priority is not None,
    }


def apply_looked_up_urgency(agent: Agent, waiter: dict[str, Any]) -> None:
    """Show what the waiter's level gives now, not what its last check saved."""
    level = agent.queue_capacity_urgency
    if waiter.get("urgency_level") is None:
        return
    if level is not None:
        capacity = waiter.get("queue_capacity")
        agent.set_queue_capacity(
            capacity,
            explicit=capacity is not None,
            multiplier=waiter.get("queue_capacity_multiplier"),
            urgency_level=level,
            bounded=waiter.get("urgency_capacity_bounded") is True,
        )
    if agent.wait_priority_urgency is not None:
        agent.wait_priority = nonnegative_int(waiter.get("priority"))


def _tui_hold_membership_tribes(
    agent: Agent,
    clan_containers: dict[tuple[str | None, str | None], Agent],
) -> tuple[str, ...]:
    from sase.core.agent_hold_identity import hold_membership_tribes

    container = clan_containers.get((agent.agent_clan, agent.agent_clan_generation))
    effective_clan = (
        agent.clan_tribe
        if agent.is_clan_container
        else (container.clan_tribe if container is not None else agent.clan_tribe)
    )
    return hold_membership_tribes(direct=(agent.tribe,), effective_clan=effective_clan)


def capacity_artifact_dir(agent: Agent) -> str:
    if agent.artifacts_dir:
        return agent.artifacts_dir
    agent_type, cl_name, raw_suffix = agent.identity
    suffix = raw_suffix or agent.raw_suffix or cl_name
    return f"memory://{agent_type.value}/{cl_name}/{suffix}"


def _parsed_artifact_path(
    agent: Agent, parsed_artifact_paths: dict[str, Any]
) -> Any | None:
    """Parse *agent*'s real artifact dir at most once per caching pass."""
    artifacts_dir = agent.artifacts_dir
    if not artifacts_dir:
        return None
    if artifacts_dir not in parsed_artifact_paths:
        try:
            parsed_artifact_paths[artifacts_dir] = parse_agent_artifact_path(
                artifacts_dir
            )
        except (OSError, RuntimeError, ValueError):
            parsed_artifact_paths[artifacts_dir] = None
    return parsed_artifact_paths[artifacts_dir]


def project_name(agent: Agent, parsed: Any | None) -> str:
    if agent.project_file:
        name = Path(agent.project_file).parent.name
        if name:
            return name
    if parsed is not None:
        return parsed.project_name
    if agent.artifacts_dir:
        try:
            return Path(agent.artifacts_dir).parents[2].name
        except IndexError:
            pass
    return ""


def _workflow_dir_name(agent: Agent, parsed: Any | None) -> str:
    if parsed is not None:
        return parsed.workflow_dir_name
    if agent.artifacts_dir:
        workflow = Path(agent.artifacts_dir).parent.name
        if workflow:
            return workflow
    if agent.workflow:
        return agent.workflow
    return "ace-run" if is_ace_run_root(agent) or agent.is_child_row else ""


def _capacity_timestamp(agent: Agent) -> str:
    if agent.raw_suffix:
        return agent.raw_suffix
    if agent.artifacts_dir:
        return Path(agent.artifacts_dir).name
    return agent.cl_name


def _appears_as_agent(agent: Agent) -> bool:
    return not (agent.is_clan_container or agent.is_named_proc) and (
        agent.appears_as_agent or is_ace_run_root(agent) or agent.is_child_row
    )


def _capacity_record_is_live(
    agent: Agent,
    *,
    has_done_marker: bool | None = None,
    is_pid_live: Callable[[int], bool] | None = None,
) -> bool:
    """Return whether *agent* holds a verified-live runner claim.

    ``runner_is_live`` is proof on its own. An unverified ``pid`` is not:
    rows the loader kept without probing (terminal loaded statuses and
    session-turn rows) must re-probe unless they are already done-marked,
    in which case no Rust consumer counts them as occupying anyway.
    """
    if agent.pid is not None and not process_identity_matches(
        agent.pid, agent.process_identity
    ):
        return False
    if agent.runner_is_live:
        return True
    if agent.pid is None:
        return False
    if not agent.pid_liveness_unverified:
        return True
    if has_done_marker is None:
        has_done_marker = agent.stop_time is not None or agent.status in {
            "DONE",
            "FAILED",
            "FAILED (RETRIED)",
        }
    if has_done_marker:
        return False
    if is_pid_live is None:
        return False
    return bool(is_pid_live(agent.pid))


def _capacity_run_started_at(agent: Agent) -> str | None:
    if agent.run_start_time is not None:
        return agent.run_start_time.isoformat()
    if agent.pid is not None and agent_lane_bucket_counts_as_running(agent):
        return None if agent.start_time is None else agent.start_time.isoformat()
    return None


def _capacity_agent_session(agent: Agent) -> str | None:
    if agent.agent_session:
        return agent.agent_session
    return (
        agent.parent_timestamp
        if agent.parent_timestamp and not agent.agent_session_parallel
        else None
    )


def _agent_session_turn_kind(agent: Agent) -> str | None:
    if agent.is_gate:
        return "gate"
    return "monitor" if agent.is_monitor else None


def _agent_session_turn_id(agent: Agent) -> str | None:
    if agent.is_gate:
        return agent.gate_id
    return agent.monitor_id if agent.is_monitor else None


def _agent_session_turn_state(agent: Agent) -> str | None:
    if agent.is_gate:
        return agent.gate_state
    return agent.monitor_state if agent.is_monitor else None


def finite_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _finite_positive_float(value: object) -> float | None:
    number = finite_float(value)
    if number is None or number <= 0.0:
        return None
    return number


def waiter_capacity_multiplier(waiter: dict[str, Any]) -> float | None:
    return _finite_positive_float(waiter.get("queue_capacity_multiplier"))


def nonnegative_int(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def waiter_threshold(waiter: dict[str, Any]) -> int | None:
    for key in ("queue_capacity", "wait_runners"):
        threshold = nonnegative_int(waiter.get(key))
        if threshold is not None:
            return threshold
    return None


def int_value(value: object) -> int | None:
    return value if type(value) is int else None


def positive_int(value: object) -> int | None:
    return value if type(value) is int and value > 0 else None


def text_value(value: object) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    return None


def blocker_tuple(value: object) -> tuple[dict[str, Any], ...]:
    if not isinstance(value, list):
        return ()
    return tuple(dict(blocker) for blocker in value if isinstance(blocker, dict))


def ordered_snapshot_waiters(value: object) -> tuple[dict[str, Any], ...]:
    if not isinstance(value, list | tuple):
        return ()
    indexed = [
        (i, dict(waiter)) for i, waiter in enumerate(value) if isinstance(waiter, dict)
    ]
    indexed.sort(
        key=lambda item: (
            positive_int(item[1].get("queue_position")) is None,
            positive_int(item[1].get("queue_position")) or item[0] + 1,
            item[0],
        )
    )
    return tuple(waiter for _, waiter in indexed)


def snapshot_waiter_is_parked(waiter: dict[str, Any]) -> bool:
    """Return Rust's ``parked`` flag, or derive it for a snapshot without one.

    Queue order and priority deference are ordinary waiting, not a blocker.
    """
    parked = waiter.get("parked")
    if isinstance(parked, bool):
        return parked
    if waiter.get("eligible") is True:
        return False
    return any(
        blocker.get("code") not in {"queue-order", "deference-window"}
        for blocker in blocker_tuple(waiter.get("blockers"))
    )


def agent_lane_bucket_counts_as_running(agent: Agent) -> bool:
    return (
        agent_status_bucket(agent) == "Running"
        and agent.status not in DISMISSABLE_STATUSES
    )


def container_is_genuinely_occupying(agent: Agent) -> bool:
    return (
        agent.pid is not None
        and agent.run_start_time is not None
        and agent.stop_time is None
        and not agent.runner_slot_yielded
        and agent.status not in {"DONE", "FAILED", "FAILED (RETRIED)"}
        # A live monitor can use the same word as its own label.
        and not (
            agent.status == CANCELED_STATUS and agent_status_bucket(agent) == "Done"
        )
    )


def is_ace_run_root(agent: Agent) -> bool:
    if agent.is_clan_container or agent.is_child_row:
        return False
    if agent.slot_requested_at:
        return True
    if agent.artifacts_dir and Path(agent.artifacts_dir).parent.name == "ace-run":
        return True
    if agent.appears_as_agent:
        return True
    workflow = agent.workflow or ""
    return workflow == "ace-run" or workflow.startswith("ace(run)")


def _participates_in_runner_slots(agent: Agent) -> bool:
    return is_ace_run_root(agent) or agent.is_agent_session_member_child


def is_live_slot_waiter(agent: Agent) -> bool:
    return (
        _participates_in_runner_slots(agent)
        and agent.pid is not None
        and bool(agent.slot_requested_at)
        and agent.status in PRE_RUN_WAIT_STATUSES
    )


def waiter_sort_key(
    agent: Agent, *, running_count: int
) -> tuple[int, int, int, int, datetime, str, str]:
    return runner_slot_queue_display_key(
        running_count=running_count,
        threshold=agent.wait_runners,
        priority=agent.wait_priority,
        slot_requested_at=agent.slot_requested_at,
        timestamp=agent.raw_suffix,
        artifact_dir=agent.artifacts_dir,
    )
