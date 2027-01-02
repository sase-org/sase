"""Presentation-neutral rich agent list projections for integrations."""

from __future__ import annotations

from collections.abc import Mapping
from collections import Counter
from dataclasses import replace
from datetime import datetime
from typing import Any

from sase.agent.running import RunningAgentInfo, list_all_agents, list_running_agents
from sase.agent.stopped_done import stopped_done_status
from sase.agent.status_buckets import (
    AGENT_STATUS_BUCKETS,
    AGENT_STATUS_BUCKET_GLYPHS,
    PRE_RUN_WAIT_STATUSES,
    runner_slot_display_status,
    status_bucket_for_values,
)
from sase.config.core import get_max_running_agents
from sase.core.agent_hold_facade import active_agent_hold_records
from sase.core.agent_scan_wire import (
    AgentArtifactRecordWire,
    AgentArtifactScanOptionsWire,
    AgentArtifactScanWire,
)
from sase.core.paths import sase_projects_dir
from sase.core.runner_slots import (
    DEFAULT_QUEUE_WEIGHT,
    runner_capacity_snapshot,
    runner_slot_queue_display_key,
)
from sase.core.time import get_timezone

from ._agent_list_entry_builder import (
    artifact_timestamp,
    build_agent_list_entry as _build_agent_list_entry,
    record_status_bucket,
)
from ._agent_list_entry_models import (
    AgentChildrenSummary as _AgentChildrenSummary,
    AgentListEntry as AgentListEntry,
    AgentRetryInfo as _AgentRetryInfo,
    AgentWaitInfo as _AgentWaitInfo,
)

__all__ = [
    "AgentListEntry",
    "agent_list_entries",
]

_CHILD_SUMMARY_SCAN_OPTIONS = AgentArtifactScanOptionsWire(
    include_prompt_step_markers=False,
    include_raw_prompt_snippets=False,
    only_workflow_dirs=("ace-run",),
    include_workflow_state=False,
)


def agent_list_entries(
    *,
    include_recent: bool = False,
    project: str | None = None,
) -> list[AgentListEntry]:
    """Return rich agent list entries for active and optionally recent agents."""
    agents = list_all_agents() if include_recent else list_running_agents()
    # Occupancy comes from Rust accounting on the listing's own records. Hand-built
    # RunningAgentInfo rows without a snapshot must pass holds_runner_slot
    # explicitly; there is no status fallback.
    runner_capacity = _runner_capacity_snapshot_from_listing(
        agents,
        snapshot=getattr(agents, "artifact_snapshot", None),
    )
    holders_from_capacity = _runner_slot_holders_from_capacity(runner_capacity, agents)
    if holders_from_capacity is None:
        runner_slot_holders = tuple(
            agent.name
            for agent in agents
            if _holds_runner_slot(agent) and agent.name is not None
        )
        runner_slots_in_use = sum(_holds_runner_slot(agent) for agent in agents)
    else:
        runner_slot_holders = holders_from_capacity
        occupied_lanes = (
            None if runner_capacity is None else runner_capacity.get("occupied_lanes")
        )
        runner_slots_in_use = (
            occupied_lanes
            if type(occupied_lanes) is int
            else sum(_holds_runner_slot(agent) for agent in agents)
        )
    now = datetime.now(get_timezone())
    snapshot = getattr(agents, "artifact_snapshot", None)
    records_by_dir = (
        {record.artifact_dir: record for record in snapshot.records}
        if snapshot is not None
        else {}
    )
    child_summaries = (
        _children_by_parent_timestamp(snapshot=snapshot, project=project)
        if agents
        else {}
    )
    entries: list[AgentListEntry] = []
    for agent in agents:
        timestamp = artifact_timestamp(agent)
        children = (
            child_summaries.get((agent.project, timestamp))
            if timestamp is not None
            else None
        )
        entries.append(
            _build_agent_list_entry(
                agent,
                record=records_by_dir.get(agent.artifacts_dir or ""),
                now=now,
                children=children,
            )
        )
    entries = _attach_runner_slot_context(
        entries,
        runner_slots_in_use,
        runner_capacity=runner_capacity,
        runner_slot_holders=runner_slot_holders,
    )
    if project:
        entries = [entry for entry in entries if entry.project == project]
    return entries


def _attach_runner_slot_context(
    entries: list[AgentListEntry],
    runner_slots_in_use: int,
    *,
    runner_capacity: dict[str, object] | None = None,
    runner_slot_holders: tuple[str, ...] = (),
) -> list[AgentListEntry]:
    (
        runner_slots_in_use,
        occupied_capacity,
        effective_limit,
        positions,
        queue_size,
        blockers,
        admission_limits,
        level_values,
    ) = _runner_slot_context(
        entries,
        runner_slots_in_use=runner_slots_in_use,
        runner_capacity=runner_capacity,
    )
    contextualized: list[AgentListEntry] = []
    for entry in entries:
        slot_queued = id(entry) in positions
        status = runner_slot_display_status(
            entry.status,
            slot_queued=slot_queued,
        )
        bucket = (
            entry.status_bucket
            if status == entry.status
            else status_bucket_for_values(status, entry.retry.retried_as_timestamp)
        )
        wait = entry.wait
        if wait.slot_requested_at:
            wait = replace(
                wait,
                runner_slots_in_use=runner_slots_in_use,
                runner_occupied_capacity=occupied_capacity,
                runner_effective_limit=effective_limit,
                runner_slot_holders=runner_slot_holders,
                runner_slot_queue_position=positions.get(id(entry)),
                runner_slot_queue_size=queue_size,
                runner_admission_limit=admission_limits.get(id(entry)),
                runner_capacity_blockers=blockers.get(id(entry), ()),
                **level_values.get(id(entry), {}),
            )
        else:
            wait = replace(
                wait,
                runner_slots_in_use=runner_slots_in_use,
                runner_occupied_capacity=occupied_capacity,
                runner_effective_limit=effective_limit,
                runner_slot_holders=runner_slot_holders,
            )
        accounting = _accounting_entry(runner_capacity, entry.artifacts_dir)
        contextualized.append(
            replace(
                entry,
                status=status,
                status_bucket=bucket,
                status_glyph=AGENT_STATUS_BUCKET_GLYPHS.get(bucket, ""),
                wait=wait,
                capacity_state=_optional_str(
                    None if accounting is None else accounting.get("state")
                ),
                capacity_charged=_finite_float(
                    None if accounting is None else accounting.get("charged_weight")
                ),
                capacity_reason=_optional_str(
                    None if accounting is None else accounting.get("reason_code")
                ),
            )
        )
    return contextualized


def _runner_capacity_snapshot_from_listing(
    agents: list[RunningAgentInfo],
    *,
    snapshot: AgentArtifactScanWire | None,
) -> dict[str, object] | None:
    if snapshot is None:
        return None
    # A listed stop can still carry the pid of its dead runner.
    stopped_dirs = {
        record.artifact_dir
        for record in snapshot.records
        if stopped_done_status(record.done) is not None
    }
    live_dirs = {
        agent.artifacts_dir
        for agent in agents
        if agent.artifacts_dir is not None
        and agent.artifacts_dir not in stopped_dirs
        and agent.pid is not None
        and agent.status not in {"DONE", "FAILED", "FAILED (RETRIED)", "MONITORED"}
    }
    return runner_capacity_snapshot(
        snapshot.records,
        lambda record: record.artifact_dir in live_dirs,
        effective_limit=float(get_max_running_agents()),
        active_holds=active_agent_hold_records(snapshot.records),
    )


def _runner_slot_context(
    entries: list[AgentListEntry],
    *,
    runner_slots_in_use: int,
    runner_capacity: dict[str, object] | None,
) -> tuple[
    int,
    float | None,
    float | None,
    dict[int, int],
    int,
    dict[int, tuple[dict[str, object], ...]],
    dict[int, float | None],
    dict[int, dict[str, Any]],
]:
    if runner_capacity is None:
        fallback_waiters = sorted(
            (entry for entry in entries if _is_live_slot_waiter(entry)),
            key=lambda entry: _runner_slot_waiter_sort_key(
                entry,
                running_count=runner_slots_in_use,
            ),
        )
        return (
            runner_slots_in_use,
            None,
            None,
            {id(entry): index for index, entry in enumerate(fallback_waiters, 1)},
            len(fallback_waiters),
            {},
            {},
            {},
        )

    by_artifact_dir = {
        entry.artifacts_dir: entry for entry in entries if entry.artifacts_dir
    }
    positions: dict[int, int] = {}
    blockers: dict[int, tuple[dict[str, object], ...]] = {}
    admission_limits: dict[int, float | None] = {}
    level_values: dict[int, dict[str, Any]] = {}
    snapshot_waiters = _ordered_snapshot_waiters(runner_capacity.get("waiters"))
    for index, waiter in enumerate(snapshot_waiters, 1):
        artifact_dir = waiter.get("artifact_dir")
        entry = (
            by_artifact_dir.get(artifact_dir) if isinstance(artifact_dir, str) else None
        )
        if entry is None:
            continue
        positions[id(entry)] = _positive_int(waiter.get("queue_position")) or index
        blockers[id(entry)] = _blocker_tuple(waiter.get("blockers"))
        admission_limits[id(entry)] = _finite_float(waiter.get("admission_limit"))
        if waiter.get("urgency_level") is not None:
            level_values[id(entry)] = _looked_up_values(waiter)
    occupied_lanes = runner_capacity.get("occupied_lanes")
    return (
        occupied_lanes if type(occupied_lanes) is int else runner_slots_in_use,
        _finite_float(runner_capacity.get("occupied_capacity")),
        _finite_float(runner_capacity.get("effective_limit")),
        positions,
        len(snapshot_waiters),
        blockers,
        admission_limits,
        level_values,
    )


def _looked_up_values(waiter: Mapping[str, Any]) -> dict[str, Any]:
    """Return what a waiter's urgency level gives now, in its entry's fields.

    The entry itself was read from the marker, which has the last check's values.
    """
    capacity = waiter.get("queue_capacity")
    explicit = waiter.get("queue_capacity_explicit") is True and capacity is not None
    return {
        "queue_capacity": capacity,
        "queue_capacity_explicit": explicit,
        "queue_capacity_multiplier": waiter.get("queue_capacity_multiplier"),
        "wait_runners": capacity,
        "wait_runners_explicit": explicit,
        "wait_priority": waiter.get("priority"),
    }


def _is_live_slot_waiter(entry: AgentListEntry) -> bool:
    return bool(
        entry.pid is not None
        and entry.wait.slot_requested_at
        and entry.status in PRE_RUN_WAIT_STATUSES
    )


def _runner_slot_waiter_sort_key(
    entry: AgentListEntry,
    *,
    running_count: int,
) -> tuple[int, int, int, int, datetime, str, str]:
    return runner_slot_queue_display_key(
        running_count=running_count,
        threshold=entry.wait.queue_capacity,
        requested_weight=(
            DEFAULT_QUEUE_WEIGHT
            if entry.wait.queue_weight is None
            else float(entry.wait.queue_weight)
        ),
        priority=entry.wait.wait_priority,
        slot_requested_at=entry.wait.slot_requested_at,
        timestamp=entry.timestamp,
        artifact_dir=entry.artifacts_dir,
    )


def _holds_runner_slot(agent: RunningAgentInfo) -> bool:
    return agent.holds_runner_slot is True


def _runner_slot_holders_from_capacity(
    runner_capacity: dict[str, object] | None,
    agents: list[RunningAgentInfo],
) -> tuple[str, ...] | None:
    """Map snapshot claims to listed agent names, or None when claims are absent."""
    if runner_capacity is None or "claims" not in runner_capacity:
        return None
    claims = runner_capacity.get("claims")
    if not isinstance(claims, list):
        return None
    by_dir = {
        agent.artifacts_dir: agent.name
        for agent in agents
        if agent.artifacts_dir is not None and agent.name is not None
    }
    names: list[str] = []
    for claim in claims:
        if not isinstance(claim, Mapping):
            continue
        owner = claim.get("owner_artifact_dir")
        name = by_dir.get(owner) if isinstance(owner, str) else None
        if name is not None:
            names.append(name)
    return tuple(names)


def _accounting_entry(
    runner_capacity: dict[str, object] | None,
    artifact_dir: str | None,
) -> dict[str, object] | None:
    if runner_capacity is None or not artifact_dir:
        return None
    accounting = runner_capacity.get("accounting")
    if not isinstance(accounting, list):
        return None
    for entry in accounting:
        if isinstance(entry, Mapping) and entry.get("artifact_dir") == artifact_dir:
            return dict(entry)
    return None


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _finite_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number == number and abs(number) < float("inf") else None


def _blocker_tuple(value: object) -> tuple[dict[str, object], ...]:
    return _mapping_tuple(value)


def _mapping_tuple(value: object) -> tuple[dict[str, object], ...]:
    if not isinstance(value, list | tuple):
        return ()
    return tuple(
        {key: item for key, item in mapping.items() if isinstance(key, str)}
        for mapping in value
        if isinstance(mapping, Mapping)
    )


def _ordered_snapshot_waiters(value: object) -> tuple[dict[str, object], ...]:
    indexed = tuple(enumerate(_mapping_tuple(value)))
    return tuple(
        waiter
        for _, waiter in sorted(
            indexed,
            key=lambda item: (
                _positive_int(item[1].get("queue_position")) is None,
                _positive_int(item[1].get("queue_position")) or item[0] + 1,
                item[0],
            ),
        )
    )


def _positive_int(value: object) -> int | None:
    if type(value) is int and value > 0:
        return value
    return None


def _children_by_parent_timestamp(
    *,
    snapshot: AgentArtifactScanWire | None = None,
    project: str | None = None,
) -> dict[tuple[str, str], _AgentChildrenSummary]:
    if snapshot is None:
        from sase.core.agent_scan_facade import scan_agent_artifacts

        snapshot = scan_agent_artifacts(
            sase_projects_dir(),
            _CHILD_SUMMARY_SCAN_OPTIONS,
        )
    counts: dict[tuple[str, str], Counter[str]] = {}
    for record in snapshot.records:
        meta = record.agent_meta
        if meta is None or not meta.parent_timestamp:
            continue
        if project and record.project_name != project:
            continue
        if meta.parent_timestamp == record.timestamp:
            continue
        key = (record.project_name, meta.parent_timestamp)
        counts.setdefault(key, Counter()).update([record_status_bucket(record)])
    return {
        key: _AgentChildrenSummary(
            count=sum(bucket_counts.values()),
            status_counts=tuple(
                (bucket, bucket_counts[bucket])
                for bucket in AGENT_STATUS_BUCKETS
                if bucket_counts.get(bucket)
            ),
        )
        for key, bucket_counts in counts.items()
    }
