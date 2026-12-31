"""Prove that a task launch may replace the agents that hold its names.

The ordinary slot rules accept a related bead ID or just a matching name. That
is enough to keep an agent, but a task launch deletes what it replaces, so each
owner of a member's or former assignee's name must be this task's, and so must
every other turn that the wipe would reach.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from sase.bead._cli_work_cleanup_targets_record import classify_artifact_record
from sase.bead._cli_work_cleanup_targets_slot import slot_owner_records
from sase.bead._cli_work_cleanup_targets_task import (
    blocked_target,
    classify_owned_record,
    leads_clan,
    running_only,
)
from sase.bead._cli_work_cleanup_targets_views import (
    AgentOwnerView,
    normalized_path_key,
    record_agent_name,
)
from sase.bead._cli_work_task_ownership import (
    agent_records,
    agent_task_ownership,
    member_name,
    ownership_evidence,
    retries_agent,
    task_records,
    vouching_records,
    worker_records,
)
from sase.bead.cli_work_cleanup_types import (
    BeadWorkSlot,
    CleanupTarget,
    TaskLaunch,
)
from sase.bead.cli_work_name_cleanup import ForcedReuseCleanupError

if TYPE_CHECKING:
    from sase.core.agent_scan_wire import AgentArtifactRecordWire


def unproven_slot_owner(
    slot: BeadWorkSlot,
    owner: dict[str, object],
    *,
    task: TaskLaunch,
    view: AgentOwnerView,
) -> CleanupTarget | None:
    """Refuse the owner of *slot* unless it was launched for exactly *task*.

    A launch as one worker may also take the task's own name from an agent that
    names no bead. A record without a name is a launch that died before it wrote
    one; only the reservation of the name leads to it.
    """
    records = {
        normalized_path_key(record.artifact_dir): record
        for record in (
            *slot_owner_records(slot.owner_name, owner, view),
            *worker_records(view, slot.owner_name),
        )
    }
    if not records:
        if slot.task_role == "worker" or not owner.get("bundle_path"):
            return None
        return blocked_target(
            slot,
            f"agent '{slot.owner_name}' is only stored as a dismissed agent, so "
            f"nothing proves that it was launched for bead {task.task_id}",
        )
    for record in records.values():
        ownership = agent_task_ownership(
            view, agent_records(view, record), task.task_id
        )
        if ownership == "owned":
            continue
        if ownership == "unknown" and (
            slot.task_role == "worker" or record_agent_name(record) is None
        ):
            continue
        return blocked_target(
            slot,
            f"agent '{slot.owner_name}' at {record.artifact_dir} does not say that "
            f"it was launched for bead {task.task_id} alone, so this launch cannot "
            "take its name",
        )
    return None


def running_retry_target(
    slot: BeadWorkSlot, *, task: TaskLaunch, view: AgentOwnerView
) -> CleanupTarget | None:
    """Keep a running retry, or a task swarm member's successful retry.

    The bead's assignee leads only to a retry of its owner, so this looks at the
    agents that were launched for the task. A retry of a researcher keeps just
    that member. A retry of the lead or the planner delivers the bead, so then
    the whole swarm counts as running.
    """
    if not task.clan or slot.task_role or slot.launch_name is None:
        return None
    from sase.agent.names._lookup_artifacts import is_success_outcome

    retries = []
    for record in task_records(view, task.task_id):
        name = member_name(record)
        if name is None or not retries_agent(view, name, slot.owner_name):
            continue
        retries.append(record)
        for target in running_only(name, (record,), "clan", task, view):
            if task.swarm_owner is None and leads_clan(slot.owner_name, task.clan):
                return replace(target, name=name, slot_id=slot.slot_id)
            return replace(
                target,
                name=name if task.swarm_owner else slot.owner_name,
                slot_id=slot.slot_id,
                detail=f"running retry {name} is working bead {task.task_id}",
                other_form=False,
            )
    if task.swarm_owner and retries:
        latest = max(retries, key=lambda record: record.timestamp)
        if latest.done and is_success_outcome(latest.done.outcome):
            return CleanupTarget(
                name=member_name(latest) or slot.owner_name,
                action="PRESERVE",
                current_state="COMPLETED",
                detail=f"retry {member_name(latest)} completed this step",
                expected_bead_id=task.task_id,
                slot_id=slot.slot_id,
                artifacts_dir=str(latest.artifact_dir),
                generation=latest.timestamp,
            )
    return None


def with_linked_turns(
    targets: Iterable[CleanupTarget], *, task: TaskLaunch | None, view: AgentOwnerView
) -> tuple[CleanupTarget, ...]:
    """Add the turns that wiping *targets* also removes, or refuse the wipe.

    A wipe follows retry and parent links. A finished retry of a replaced agent
    goes with it, and the preview has to list it. A link to a running agent, or
    to one that is not this task's, stops the cleanup. Without a *task*, the
    linked agent must not work on another bead than the one that leads to it.
    """
    listed = tuple(targets)
    kept = {_target_key(target) for target in listed if target.preserved}
    removed = {
        _target_key(target): target
        for target in listed
        if target.destructive and target.artifacts_dir
    }
    if not removed:
        return listed
    links = _LinkIndex(view)
    added: list[CleanupTarget] = []
    pending = list(removed.items())
    while pending:
        key, target = pending.pop()
        for record in links.reached_from(key):
            linked = normalized_path_key(record.artifact_dir)
            if linked in removed:
                continue
            found = _linked_target(
                target, record, running=linked in kept, task=task, view=view
            )
            removed[linked] = found
            added.append(found)
            if not found.blocked:
                pending.append((linked, found))
    return (*listed, *added)


def with_ownership_evidence(
    targets: Iterable[CleanupTarget], view: AgentOwnerView
) -> tuple[CleanupTarget, ...]:
    """Record on each target what its metadata says about its owner now."""
    return tuple(
        replace(target, evidence=ownership_evidence(record))
        if not target.evidence and (record := _target_record(target, view)) is not None
        else target
        for target in targets
    )


def ownership_facts(
    targets: Iterable[CleanupTarget], *, task: TaskLaunch, view: AgentOwnerView
) -> tuple[tuple[str, str], ...]:
    """Return every directory that proves *targets*, with what it says."""
    facts: dict[str, str] = {}
    for target in targets:
        record = _target_record(target, view)
        if record is None:
            continue
        for witness in vouching_records(view, record, task.task_id):
            facts[str(witness.artifact_dir)] = ownership_evidence(witness)
    return tuple(sorted(facts.items()))


class _LinkIndex:
    """Which turns a wipe reaches from another turn, by retry and parent links."""

    def __init__(self, view: AgentOwnerView) -> None:
        self._records = view.records_by_artifact_dir
        self._by_suffix: dict[str, list[AgentArtifactRecordWire]] = {}
        self._by_ref: dict[str, list[AgentArtifactRecordWire]] = {}
        for record in self._records.values():
            self._by_suffix.setdefault(_suffix(record), []).append(record)
            for ref in _refs(record):
                self._by_ref.setdefault(ref, []).append(record)

    def reached_from(self, key: str) -> tuple[AgentArtifactRecordWire, ...]:
        record = self._records.get(key)
        if record is None:
            return ()
        reached: list[AgentArtifactRecordWire] = []
        for suffix in (_suffix(record), *_successors(record)):
            reached.extend(self._by_suffix.get(suffix, ()))
            reached.extend(self._by_ref.get(suffix, ()))
        return tuple(reached)


def _suffix(record: AgentArtifactRecordWire) -> str:
    return Path(str(record.artifact_dir)).name


def _refs(record: AgentArtifactRecordWire) -> set[str]:
    values = {
        getattr(source, field, None)
        for source in (record.agent_meta, record.done)
        for field in (
            "parent_timestamp",
            "retry_of_timestamp",
            "retry_chain_root_timestamp",
        )
    }
    return {value for value in values if value}


def _successors(record: AgentArtifactRecordWire) -> set[str]:
    values = {
        getattr(source, "retried_as_timestamp", None)
        for source in (record.agent_meta, record.done)
    }
    return {value for value in values if value}


def _linked_target(
    target: CleanupTarget,
    record: AgentArtifactRecordWire,
    *,
    running: bool,
    task: TaskLaunch | None,
    view: AgentOwnerView,
) -> CleanupTarget:
    """List *record*, which goes with *target*, or refuse to replace *target*."""
    name = record_agent_name(record) or target.name
    slot = BeadWorkSlot(
        slot_id=target.slot_id,
        owner_name=name,
        expected_bead_id=target.expected_bead_id,
        launch_name=None,
    )
    refusal = (
        f"replacing '{target.name}' would also remove {name} at "
        f"{record.artifact_dir}, which this cleanup did not list because "
    )
    if running:
        return blocked_target(slot, f"{refusal}it is still in use")
    if task is not None:
        ownership = agent_task_ownership(
            view, agent_records(view, record), task.task_id
        )
        if ownership != "owned":
            return blocked_target(
                slot,
                f"{refusal}nothing proves that it was launched for bead "
                f"{task.task_id} alone",
            )
    elif (own := _assigned_bead(record)) not in (None, target.expected_bead_id):
        return blocked_target(slot, f"{refusal}it works on bead {own}")
    try:
        if task is not None:
            linked = classify_owned_record(
                slot, record, owner_name=name, membership="session", view=view
            )
        else:
            linked = classify_artifact_record(
                slot,
                record,
                owner_name=name,
                bead_assignees={},
                membership="session",
                view=view,
            )
    except ForcedReuseCleanupError as exc:
        return blocked_target(slot, f"{refusal}{exc}")
    if not linked.destructive:
        return blocked_target(slot, f"{refusal}it is still in use")
    return replace(linked, detail=f"{linked.detail} (linked to {target.name})")


def _assigned_bead(record: AgentArtifactRecordWire) -> str | None:
    meta = record.agent_meta
    return None if meta is None else meta.phase_bead_id or meta.bead_id or None


def _target_key(target: CleanupTarget) -> str:
    return normalized_path_key(target.artifacts_dir) if target.artifacts_dir else ""


def _target_record(
    target: CleanupTarget, view: AgentOwnerView
) -> AgentArtifactRecordWire | None:
    if not target.artifacts_dir:
        return None
    return view.records_by_artifact_dir.get(_target_key(target))


__all__ = [
    "ownership_facts",
    "running_retry_target",
    "unproven_slot_owner",
    "with_linked_turns",
    "with_ownership_evidence",
]
