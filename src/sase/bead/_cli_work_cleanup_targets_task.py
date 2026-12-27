"""Classify the owners of a task bead that may change shape on a relaunch.

Three slots exist only for a task launch, and ``BeadWorkSlot.task_role`` names
them:

- ``worker``: the task's own name, for a launch as one worker. A finished swarm
  whose clan has that name is replaced as a whole.
- ``swarm``: the same name, for a launch as a swarm whose clan is called that. A
  finished worker or session is replaced.
- ``former``: the bead's assignee, when it is not part of the new launch.

Changing shape is stricter than a retry. Every replaced group must belong to
exactly this task, and an owner that waits, is held, or comes back by itself
counts as running, because its prompt was written for the other shape.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from typing import TYPE_CHECKING

from sase.bead._cli_work_cleanup_targets_record import classify_artifact_record
from sase.bead._cli_work_cleanup_targets_views import (
    AgentOwnerView,
    OwnerRecordLookup,
    record_agent_name,
)
from sase.bead._cli_work_task_ownership import (
    ClanGeneration,
    clan_generations,
    group_task_ownership,
    ownership_evidence,
    record_task_ownership,
    same_agent_name,
    task_clan_names,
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

#: The members of a swarm that can own its task bead.
_SWARM_OWNER_SUFFIXES = (".final", ".plan")
_CLAN_RELEASE_EVIDENCE = "clan"


def classify_task_slot_owner(
    slot: BeadWorkSlot,
    owner: dict[str, object],
    *,
    task: TaskLaunch,
    assignee: str,
    view: AgentOwnerView,
) -> tuple[CleanupTarget, ...] | None:
    """Classify the owner of the task's own name when it has the other shape.

    ``None`` means that this launch keeps the shape, so the ordinary rules for
    the slot apply.
    """
    is_clan = owner.get("container_kind") == "clan"
    if slot.task_role == "worker" and is_clan:
        return _replaced_swarm_targets(slot, task=task, assignee=assignee, view=view)
    if slot.task_role == "swarm":
        if is_clan:
            return _kept_clan_targets(slot, task=task, view=view)
        return _replaced_worker_targets(
            slot, owner, task=task, assignee=assignee, view=view
        )
    return None


def _replaced_swarm_targets(
    slot: BeadWorkSlot, *, task: TaskLaunch, assignee: str, view: AgentOwnerView
) -> tuple[CleanupTarget, ...] | None:
    """Every member of the clan named after the task, which one worker replaces."""
    generations = clan_generations(view, slot.owner_name)
    if not generations:
        return None
    foreign = _foreign_clan_target(slot, generations, task=task)
    if foreign is not None:
        return (foreign,)
    members_by_name = {name for item in generations for name in item.member_names}
    if not _assignee_is_known(assignee, members_by_name, task, view):
        return (_foreign_assignee(slot, assignee, task),)
    members = _owned_targets(
        slot,
        (record for generation in generations for record in generation.records),
        membership="clan",
        view=view,
    )
    if any(target.blocked for target in members):
        return tuple(target for target in members if not target.destructive)
    running = tuple(target for target in members if target.preserved)
    if running:
        return running
    return (
        *members,
        CleanupTarget(
            name=slot.owner_name,
            action="RELEASE",
            current_state="finished",
            detail=f"clan name of the finished swarm for bead {task.task_id}",
            expected_bead_id=slot.expected_bead_id,
            slot_id=slot.slot_id,
            evidence=_CLAN_RELEASE_EVIDENCE,
        ),
    )


def _replaced_worker_targets(
    slot: BeadWorkSlot,
    owner: dict[str, object],
    *,
    task: TaskLaunch,
    assignee: str,
    view: AgentOwnerView,
) -> tuple[CleanupTarget, ...] | None:
    """Every turn of the worker named after the task, which a swarm replaces."""
    records = worker_records(view, slot.owner_name)
    if not records:
        if owner.get("bundle_path") and not owner.get("container_kind"):
            return (
                _blocked(
                    slot,
                    f"agent '{slot.owner_name}' is only stored as a dismissed "
                    "agent, so nothing proves that it was launched for bead "
                    f"{task.task_id}",
                ),
            )
        return None
    if group_task_ownership(records, task.task_id) != "owned":
        return (
            _blocked(
                slot,
                f"agent '{slot.owner_name}' does not say that it was launched for "
                f"bead {task.task_id}, so a swarm cannot take its name",
            ),
        )
    if not _assignee_is_known(assignee, (), task, view):
        return (_foreign_assignee(slot, assignee, task),)
    targets = _owned_targets(slot, records, membership="session", view=view)
    if any(target.blocked for target in targets):
        return tuple(target for target in targets if not target.destructive)
    return tuple(target for target in targets if target.preserved) or targets


def _kept_clan_targets(
    slot: BeadWorkSlot, *, task: TaskLaunch, view: AgentOwnerView
) -> tuple[CleanupTarget, ...] | None:
    """Nothing for the task's own clan, whose members have their own slots."""
    generations = clan_generations(view, slot.owner_name)
    if not generations:
        return None
    foreign = _foreign_clan_target(slot, generations, task=task)
    return () if foreign is None else (foreign,)


def classify_former_assignee(
    slot: BeadWorkSlot, *, task: TaskLaunch, view: AgentOwnerView
) -> tuple[CleanupTarget, ...] | None:
    """Classify an assignee that led an earlier swarm of this task.

    Such a swarm keeps its agents and history, because the new launch does not
    need any of its names. Whether it still runs is :func:`other_swarm_targets`'
    question. ``None`` means that the ordinary rules apply to the assignee.
    """
    assignee = slot.owner_name
    records = worker_records(view, assignee)
    clans = {
        record.agent_meta.agent_clan
        for record in records
        if record.agent_meta is not None and record.agent_meta.agent_clan
    }
    if not assignee.endswith(_SWARM_OWNER_SUFFIXES):
        # A member of the epic below this task has a related bead, which is
        # enough for the ordinary rules but not to replace it.
        if clans and group_task_ownership(records, task.task_id) == "foreign":
            return (_unproven_assignee(slot, task),)
        return None
    if not records:
        return ()
    if not clans:
        in_new_clan = bool(task.clan) and assignee.startswith(f"{task.clan}.")
        if in_new_clan or group_task_ownership(records, task.task_id) != "unknown":
            return None
        return (_unproven_assignee(slot, task),)
    if task.clan and any(same_agent_name(view, clan, task.clan) for clan in clans):
        return None
    dirs = {str(record.artifact_dir) for record in records}
    for clan in clans:
        for generation in clan_generations(view, clan):
            if dirs.isdisjoint(str(item.artifact_dir) for item in generation.records):
                continue
            if group_task_ownership(generation.records, task.task_id) != "owned":
                return (_unproven_assignee(slot, task),)
    return ()


def other_running_targets(
    *, task: TaskLaunch, handled_clan: str | None, view: AgentOwnerView
) -> tuple[CleanupTarget, ...]:
    """Return the running agents of this task that the new launch does not cover.

    Finds them by the bead they were launched for, so it works without an
    assignee. *handled_clan* is the clan whose members have slots already.
    """
    targets: list[CleanupTarget] = []
    for clan in task_clan_names(view, task.task_id):
        if any(
            known and same_agent_name(view, clan, known)
            for known in (task.clan, handled_clan)
        ):
            continue
        for generation in clan_generations(view, clan):
            if group_task_ownership(generation.records, task.task_id) == "owned":
                targets.extend(
                    _running_only(clan, generation.records, "clan", task, view)
                )
    if task.clan and not same_agent_name(view, task.clan, task.task_id):
        worker = worker_records(view, task.task_id)
        if group_task_ownership(worker, task.task_id) == "owned":
            targets.extend(_running_only(task.task_id, worker, "session", task, view))
    return tuple(targets)


def clan_stays_populated(
    clan: str, targets: Iterable[CleanupTarget], view: AgentOwnerView
) -> bool:
    """Whether *clan* still has a member once the destructive *targets* are gone."""
    from sase.bead._cli_work_cleanup_targets_views import normalized_path_key

    removed = {
        normalized_path_key(target.artifacts_dir)
        for target in targets
        if target.destructive and target.artifacts_dir
    }
    return any(
        normalized_path_key(record.artifact_dir) not in removed
        for generation in clan_generations(view, clan)
        for record in generation.records
        if record.agent_meta is not None and record.agent_meta.agent_clan
    )


def mark_other_form(
    slot: BeadWorkSlot, target: CleanupTarget, task: TaskLaunch | None
) -> CleanupTarget:
    """Mark a running owner that works on *task* in another shape than a swarm.

    When a swarm replaces a single agent, one that still waits counts as
    running, because the swarm's other members would start without it.
    """
    if task is None or not task.clan or slot.task_role not in ("former", "swarm"):
        return target
    if target.action == "KILL" and not _leads_clan(target.name, task.clan):
        target = replace(target, action="PRESERVE")
    return replace(target, other_form=True) if target.preserved else target


def _leads_clan(name: str, clan: str) -> bool:
    """Whether *name* is the lead or planner of *clan*, or one of its turns.

    ``<clan>.r0`` is not: when the clan is named after the task, that is a retry
    of the task's single worker.
    """
    prefix = f"{clan}."
    role = name.removeprefix(prefix).partition("--")[0].partition(".")[0]
    return name.startswith(prefix) and role in {"final", "plan"}


def _classify_owned_record(
    slot: BeadWorkSlot,
    record: AgentArtifactRecordWire,
    *,
    owner_name: str,
    membership: str,
    view: OwnerRecordLookup,
) -> CleanupTarget:
    """Classify one turn of a group whose ownership is proven.

    A turn that waits counts as running here, and so does a gate that still
    waits for a person: neither may be replaced by a launch in another shape.
    """
    target = classify_artifact_record(
        slot,
        record,
        owner_name=owner_name,
        bead_assignees={},
        membership="clan" if membership == "clan" else "session",
        view=view,
    )
    if not target.preserved and _is_waiting(record, target):
        target = replace(target, action="PRESERVE", current_state="WAITING")
    return replace(
        target,
        evidence=ownership_evidence(record),
        other_form=target.preserved,
    )


def fresh_owned_target(
    target: CleanupTarget,
    record: AgentArtifactRecordWire,
    *,
    slot: BeadWorkSlot,
    view: OwnerRecordLookup,
) -> CleanupTarget | None:
    """Reclassify an approved target, or ``None`` when its ownership changed."""
    if ownership_evidence(record) != target.evidence:
        return None
    meta = record.agent_meta
    return _classify_owned_record(
        slot,
        record,
        owner_name=target.name,
        membership="clan" if meta is not None and meta.agent_clan else "session",
        view=view,
    )


def _owned_targets(
    slot: BeadWorkSlot,
    records: Iterable[AgentArtifactRecordWire],
    *,
    membership: str,
    view: AgentOwnerView,
) -> tuple[CleanupTarget, ...]:
    targets: list[CleanupTarget] = []
    for record in records:
        name = record_agent_name(record) or slot.owner_name
        try:
            targets.append(
                _classify_owned_record(
                    slot, record, owner_name=name, membership=membership, view=view
                )
            )
        except ForcedReuseCleanupError as exc:
            targets.append(replace(_blocked(slot, str(exc)), name=name))
    return tuple(targets)


def _running_only(
    owner_name: str,
    records: Iterable[AgentArtifactRecordWire],
    membership: str,
    task: TaskLaunch,
    view: AgentOwnerView,
) -> tuple[CleanupTarget, ...]:
    slot = BeadWorkSlot(
        slot_id=f"{task.task_id}:{owner_name}",
        owner_name=owner_name,
        expected_bead_id=task.task_id,
        launch_name=None,
    )
    return tuple(
        target
        for target in _owned_targets(slot, records, membership=membership, view=view)
        if not target.destructive
    )


def _is_waiting(record: AgentArtifactRecordWire, target: CleanupTarget) -> bool:
    if target.action == "KILL":
        return True
    meta = record.agent_meta
    if meta is None or record.has_done_marker or meta.stopped_at:
        return False
    turn = meta.agent_session_turn
    return meta.turn_kind == "gate" and getattr(turn, "state", None) == "pending"


def _foreign_clan_target(
    slot: BeadWorkSlot, generations: tuple[ClanGeneration, ...], *, task: TaskLaunch
) -> CleanupTarget | None:
    for generation in generations:
        if group_task_ownership(generation.records, task.task_id) == "owned":
            continue
        others = sorted(
            record_agent_name(record) or "unnamed"
            for record in generation.records
            if record_task_ownership(record, task.task_id) != "owned"
        )
        return _blocked(
            slot,
            f"clan '{slot.owner_name}' (generation {generation.generation or 'unknown'})"
            f" does not belong to bead {task.task_id} alone: {', '.join(others)}",
        )
    return None


def _assignee_is_known(
    assignee: str,
    members: Iterable[str],
    task: TaskLaunch,
    view: AgentOwnerView,
) -> bool:
    """Whether the bead's *assignee* leaves the replaced agents free to go.

    That is nobody, the task's own worker, one of *members*, a retry of either,
    or the owner of an earlier swarm, which has a slot of its own.
    """
    if not assignee:
        return True
    from sase.core.agent_identity_facade import agent_name_ancestors

    lineage = (assignee, *agent_name_ancestors(assignee, view.identity))
    known = (task.task_id, *members)
    return assignee.endswith(_SWARM_OWNER_SUFFIXES) or any(
        same_agent_name(view, name, item) for name in lineage for item in known
    )


def _foreign_assignee(
    slot: BeadWorkSlot, assignee: str, task: TaskLaunch
) -> CleanupTarget:
    return _blocked(
        slot,
        f"bead {task.task_id} is assigned to {assignee}, which does not match "
        f"the owner '{slot.owner_name}' that this launch would replace",
    )


def _unproven_assignee(slot: BeadWorkSlot, task: TaskLaunch) -> CleanupTarget:
    return _blocked(
        slot,
        f"bead {task.task_id} is assigned to {slot.owner_name}, but nothing "
        "proves that this agent and its clan were launched for the bead",
    )


def _blocked(slot: BeadWorkSlot, detail: str) -> CleanupTarget:
    return CleanupTarget(
        name=slot.owner_name,
        action="BLOCKED",
        current_state="blocked",
        detail=detail,
        expected_bead_id=slot.expected_bead_id,
        slot_id=slot.slot_id,
    )


__all__ = [
    "clan_stays_populated",
    "classify_former_assignee",
    "classify_task_slot_owner",
    "fresh_owned_target",
    "mark_other_form",
    "other_running_targets",
]
