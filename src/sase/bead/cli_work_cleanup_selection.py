"""Preview and launch selection for deterministic bead-work cleanup."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from pathlib import Path
import sys
from typing import TYPE_CHECKING

from sase.bead.cli_work_cleanup_holds import held_cleanup_target
from sase.bead.cli_work_cleanup_targets import (
    clan_stays_populated,
    classify_former_assignee,
    classify_slot_owner,
    classify_task_slot_owner,
    former_assignee_is_proven,
    load_agent_owner_view,
    mark_other_form,
    other_running_targets,
    ownership_facts,
    running_retry_target,
    unproven_slot_owner,
    with_linked_turns,
    with_ownership_evidence,
    with_stored_copies,
)
from sase.bead.cli_work_cleanup_types import (
    BeadWorkLaunchSelection,
    BeadWorkSlot,
    CleanupPreview,
    CleanupTarget,
    TaskLaunch,
)
from sase.bead.cli_work_name_cleanup import ForcedReuseCleanupError

if TYPE_CHECKING:
    from sase.agent.launch_timing import LaunchTimingRecorder
    from sase.agent.names._registry_batch import RegisteredNameReservationSnapshot
    from sase.bead.cli_work_cleanup_targets import OwnerRecordLookup


def preview_bead_work_force_reuse(
    query: str,
    *,
    expected_names: set[str],
    extra_cleanup_names: frozenset[str] = frozenset(),
    expected_bead_ids: dict[str, str] | None = None,
    bead_assignees: dict[str, str] | None = None,
    timer: LaunchTimingRecorder | None = None,
) -> CleanupPreview:
    """Describe every owner or stale reservation a live cleanup will affect."""
    if expected_bead_ids is not None:
        slots = tuple(
            BeadWorkSlot(
                slot_id=name,
                owner_name=name,
                expected_bead_id=expected_bead_ids[name],
                launch_name=name,
            )
            for name in sorted(expected_names)
        ) + tuple(
            BeadWorkSlot(
                slot_id=name,
                owner_name=name,
                expected_bead_id=expected_bead_ids.get(name, name),
                launch_name=None,
                allow_populated_clan_skip=True,
            )
            for name in sorted(extra_cleanup_names)
        )
        return preview_bead_work_launch_selection(
            query,
            slots=slots,
            directive_names=expected_names,
            bead_assignees=bead_assignees or {},
            timer=timer,
        )

    from sase.bead.cli_work_legacy_preview import (
        preview_legacy_bead_work_force_reuse,
    )

    return preview_legacy_bead_work_force_reuse(
        query,
        expected_names=expected_names,
        extra_cleanup_names=extra_cleanup_names,
    )


def preview_bead_work_launch_selection(
    query: str,
    *,
    slots: Sequence[BeadWorkSlot],
    directive_names: set[str],
    bead_assignees: dict[str, str],
    timer: LaunchTimingRecorder | None = None,
    task: TaskLaunch | None = None,
) -> CleanupPreview:
    """Return the assignment-aware relaunch selection for rendered bead work."""
    from sase.agent.launch_validation import force_reuse_owner_names
    from sase.agent.multi_prompt import split_segments_protecting_fences

    parsed_directive_names = set(
        force_reuse_owner_names(split_segments_protecting_fences(query))
    )
    if parsed_directive_names != set(directive_names):
        raise ForcedReuseCleanupError(
            "rendered bead-work prompt force-reuse names "
            f"{sorted(parsed_directive_names)} do not match the planned agent "
            f"names {sorted(directive_names)}; aborting forced reuse preview"
        )

    selection = select_bead_work_launch(
        slots=tuple(slots),
        bead_assignees=bead_assignees,
        timer=timer,
        task=task,
    )
    return CleanupPreview(targets=selection.targets, selection=selection)


def select_bead_work_launch(
    *,
    slots: tuple[BeadWorkSlot, ...],
    bead_assignees: dict[str, str],
    timer: LaunchTimingRecorder | None = None,
    task: TaskLaunch | None = None,
) -> BeadWorkLaunchSelection:
    """Classify current owners and compute the relaunch subset.

    With *task*, an owner that runs the same bead in another shape stops the
    whole launch: nothing is launched and nothing is cleaned up. Whatever such a
    launch replaces must be proven to be the task's.
    """
    from sase.agent.names import registered_name_reservation_snapshot

    targeted = _select_preserved_slots_from_registry(
        slots, bead_assignees=bead_assignees, timer=timer, task=task
    )
    if targeted is not None:
        return targeted

    if timer is None:
        view = load_agent_owner_view()
        registry_snapshot = registered_name_reservation_snapshot()
    else:
        with timer.stage("owner_discovery", full_scans=1):
            view = load_agent_owner_view()
        with timer.stage("registry_read", relevant_row_reads=len(slots)):
            registry_snapshot = registered_name_reservation_snapshot()
    owner_by_name = _lookup_slot_owners(slots, registry_snapshot)
    drifted_names = _drifted_owner_names(slots, view=view, owner_by_name=owner_by_name)
    if drifted_names:
        listed = ", ".join(drifted_names)
        print(
            "agent-name registry is missing "
            f"{len(drifted_names)} owner(s) found in agent artifacts "
            f"({listed}); rebuilding the registry before cleanup selection",
            file=sys.stderr,
        )
        from sase.agent.names import rebuild_name_registry

        if timer is None:
            rebuild_name_registry()
            registry_snapshot = registered_name_reservation_snapshot()
        else:
            with timer.stage(
                "registry_drift_repair",
                drifted_owner_count=len(drifted_names),
            ):
                rebuild_name_registry()
                registry_snapshot = registered_name_reservation_snapshot()
        owner_by_name = _lookup_slot_owners(slots, registry_snapshot)
    targets: list[CleanupTarget] = []
    owner_present_by_slot: dict[str, int] = {}
    preserved_slots: set[str] = set()
    blocked_slots: set[str] = set()
    settled_formers: set[BeadWorkSlot] = set()
    if task is not None:
        for slot in slots:
            if slot.task_role != "former":
                continue
            former = classify_former_assignee(slot, task=task, view=view)
            if former is None:
                continue
            settled_formers.add(slot)
            targets.extend(former)
            blocked_slots.update(target.slot_id for target in former)
        if settled_formers and not blocked_slots:
            slots = _allow_former_assignees(
                slots,
                settled_formers,
                proven=frozenset(
                    slot.owner_name
                    for slot in settled_formers
                    if former_assignee_is_proven(slot, task=task, view=view)
                ),
            )
        handled_clan = next(
            (
                slot.owner_name
                for slot in slots
                if slot.task_role == "worker"
                and _is_clan_owner(owner_by_name.get(slot.owner_name))
            ),
            None,
        )
        targets.extend(
            other_running_targets(
                task=task, slots=slots, handled_clan=handled_clan, view=view
            )
        )

    for slot in slots:
        if slot in settled_formers:
            continue
        held = held_cleanup_target(
            slot, owner_name=slot.owner_name, identity=view.identity
        )
        if held is not None:
            owner_present_by_slot[slot.slot_id] = (
                owner_present_by_slot.get(slot.slot_id, 0) + 1
            )
            owner = owner_by_name.get(slot.owner_name)
            refusal = (
                None
                if task is None or owner is None or slot.task_role == "swarm"
                else unproven_slot_owner(slot, owner, task=task, view=view)
            )
            if refusal is not None:
                blocked_slots.add(slot.slot_id)
                targets.append(refusal)
                continue
            preserved_slots.add(slot.slot_id)
            targets.append(mark_other_form(slot, held, task))
            continue
        retry = (
            None if task is None else running_retry_target(slot, task=task, view=view)
        )
        if retry is not None:
            preserved_slots.add(slot.slot_id)
            targets.append(retry)
            continue
        owner = owner_by_name.get(slot.owner_name)
        if owner is None:
            records = view.records_for_agent_name(slot.owner_name)
            if records:
                dirs = ", ".join(
                    str(getattr(record, "artifact_dir", "")) for record in records
                )
                blocked = CleanupTarget(
                    name=slot.owner_name,
                    action="BLOCKED",
                    current_state="blocked",
                    detail=(
                        f"agent name '{slot.owner_name}' has artifact owner(s) "
                        f"at {dirs} that the agent-name registry does not "
                        "record even after a rebuild; run `sase doctor -v` "
                        "and retry"
                    ),
                    expected_bead_id=slot.expected_bead_id,
                    slot_id=slot.slot_id,
                    artifacts_dir=str(getattr(records[0], "artifact_dir", "")),
                )
                blocked_slots.add(slot.slot_id)
                targets.append(blocked)
            continue
        try:
            classified = (
                None
                if task is None
                else classify_task_slot_owner(
                    slot,
                    owner,
                    task=task,
                    assignee=bead_assignees.get(task.task_id, ""),
                    view=view,
                )
            )
            if classified == ():
                continue
            if classified is None:
                classified = classify_slot_owner(
                    slot,
                    owner,
                    bead_assignees=bead_assignees,
                    view=view,
                )
                if (
                    task is not None
                    and classified is not None
                    and not any(target.blocked for target in classified)
                    and (
                        refusal := unproven_slot_owner(
                            slot, owner, task=task, view=view
                        )
                    )
                    is not None
                ):
                    classified = (refusal,)
        except ForcedReuseCleanupError as exc:
            classified = (
                CleanupTarget(
                    name=slot.owner_name,
                    action="BLOCKED",
                    current_state="blocked",
                    detail=str(exc),
                    expected_bead_id=slot.expected_bead_id,
                    slot_id=slot.slot_id,
                ),
            )
        if classified is None:
            continue
        if task is not None and task.swarm_owner and not slot.task_role:
            classified = _resume_swarm_member(classified)
        classified = tuple(mark_other_form(slot, target, task) for target in classified)
        owner_present_by_slot[slot.slot_id] = (
            owner_present_by_slot.get(slot.slot_id, 0) + 1
        )
        if any(target.blocked for target in classified):
            blocked_slots.add(slot.slot_id)
            targets.extend(target for target in classified if not target.destructive)
            continue
        targets.extend(classified)
        if any(target.preserved for target in classified):
            preserved_slots.add(slot.slot_id)

    if any(target.other_form and target.preserved for target in targets) and not any(
        target.blocked for target in targets
    ):
        return BeadWorkLaunchSelection(
            slots=slots,
            targets=_distinct_targets(target for target in targets if target.preserved),
            launch_names=frozenset(),
            task=task,
        )

    collisions = sorted(
        slot_id for slot_id, count in owner_present_by_slot.items() if count > 1
    )
    if collisions:
        raise ForcedReuseCleanupError(
            "multiple existing owners match one bead-work logical slot: "
            + ", ".join(collisions)
        )

    ownership: tuple[tuple[str, str], ...] = ()
    if task is not None:
        targets = list(
            with_ownership_evidence(
                with_linked_turns(targets, task=task, view=view), view
            )
        )
        ownership = ownership_facts(targets, task=task, view=view)
    else:
        # A blocked slot loses its launch, so what it links to stays too.
        stay = {target.slot_id for target in targets if target.blocked}
        targets = [
            *(target for target in targets if target.slot_id in stay),
            *with_stored_copies(
                with_linked_turns(
                    (target for target in targets if target.slot_id not in stay),
                    task=None,
                    view=view,
                ),
                owner_by_name,
            ),
        ]
    blocked_slots.update(target.slot_id for target in targets if target.blocked)

    launch_names: set[str] = set()
    seen_slot_ids: set[str] = set()
    for slot in slots:
        if slot.slot_id in seen_slot_ids:
            continue
        seen_slot_ids.add(slot.slot_id)
        if slot.slot_id in preserved_slots or slot.slot_id in blocked_slots:
            continue
        if slot.launch_name is not None:
            launch_names.add(slot.launch_name)

    return BeadWorkLaunchSelection(
        slots=slots,
        targets=tuple(targets),
        launch_names=frozenset(launch_names),
        task=task,
        joins_clan=bool(
            task is not None
            and task.clan
            and clan_stays_populated(task.clan, targets, view)
        ),
        ownership=ownership,
    )


def _resume_swarm_member(
    targets: tuple[CleanupTarget, ...],
) -> tuple[CleanupTarget, ...]:
    """Leave a waiting or successful member in place, including its earlier turns."""
    from sase.agent.names._lookup_artifacts import is_success_outcome

    if not targets or any(target.blocked or target.preserved for target in targets):
        return targets
    latest = max(targets, key=lambda target: target.generation)
    if latest.current_state == "WAITING" or is_success_outcome(
        latest.current_state.lower()
    ):
        return (replace(latest, action="PRESERVE"),)
    return targets


def _is_clan_owner(owner: dict[str, object] | None) -> bool:
    return owner is not None and owner.get("container_kind") == "clan"


def _allow_former_assignees(
    slots: tuple[BeadWorkSlot, ...],
    formers: set[BeadWorkSlot],
    *,
    proven: frozenset[str],
) -> tuple[BeadWorkSlot, ...]:
    """Let the other slots keep a verified former assignee on the bead."""
    names = tuple(sorted(proven))
    return tuple(
        slot
        if slot in formers
        else replace(
            slot,
            allowed_bead_assignees=tuple(
                dict.fromkeys((*slot.allowed_bead_assignees, *names))
            ),
        )
        for slot in slots
    )


def _distinct_targets(
    targets: Iterable[CleanupTarget],
) -> tuple[CleanupTarget, ...]:
    """Drop a running owner that two slots found, but not what stops the launch."""
    by_owner: dict[tuple[str, str], CleanupTarget] = {}
    for target in targets:
        key = (target.name, target.artifacts_dir)
        if key not in by_owner or target.other_form:
            by_owner[key] = target
    return tuple(by_owner.values())


def _select_preserved_slots_from_registry(
    slots: tuple[BeadWorkSlot, ...],
    *,
    bead_assignees: dict[str, str],
    timer: LaunchTimingRecorder | None,
    task: TaskLaunch | None = None,
) -> BeadWorkLaunchSelection | None:
    """Return an all-preserved selection without scanning unrelated history.

    This is the already-running fast path: every logical slot must already be a
    concrete registry owner whose targeted artifact check is PRESERVE. Agent-session
    and clan containers, missing owners, and destructive or blocked states fall
    through to the full archive view. The one exception is the clan that a task's
    swarm shares its name with, once a running member proves that it is this one.
    """
    from sase.agent.names._registry_store import read_registry, registry_path
    from sase.bead.cli_work_cleanup_targets import (
        TargetedOwnerLookup,
        classify_artifact_record,
        is_task_clan_generation,
        lookup_registry_entry_without_rebuild,
        targeted_task_ownership,
    )
    from sase.core.agent_identity_facade import AgentIdentitySnapshot
    from sase.core.agent_scan_facade import scan_agent_artifact_dirs
    from sase.core.agent_scan_wire import (
        AgentArtifactRecordWire,
        AgentArtifactScanOptionsWire,
    )
    from sase.core.paths import sase_projects_dir

    if not slots:
        return None
    data = read_registry(registry_path())
    if data is None:
        return None
    entries = data.get("entries")
    if not isinstance(entries, dict):
        return None

    identity = AgentIdentitySnapshot.current()
    view = TargetedOwnerLookup(identity=identity)
    targets: list[CleanupTarget] = []
    artifact_dirs: list[str] = []
    owners: list[tuple[BeadWorkSlot, dict[str, object]]] = []
    own_clan: dict[str, object] | None = None
    for slot in slots:
        owner = lookup_registry_entry_without_rebuild(
            slot.owner_name, identity=identity, entries=entries
        )
        if owner is None:
            if slot.allow_populated_clan_skip:
                continue
            return None
        if (
            slot.task_role == "swarm"
            and slot.allow_populated_clan_skip
            and _is_clan_owner(owner)
        ):
            own_clan = owner
            continue
        if owner.get("container_kind"):
            return None
        artifacts_dir = owner.get("artifacts_dir")
        if not isinstance(artifacts_dir, str) or not artifacts_dir:
            return None
        artifact_dirs.append(artifacts_dir)
        owners.append((slot, owner))

    if timer is None:
        snapshot = scan_agent_artifact_dirs(
            sase_projects_dir(),
            artifact_dirs,
            AgentArtifactScanOptionsWire(include_prompt_step_markers=False),
        )
    else:
        with timer.stage(
            "owner_discovery",
            full_scans=0,
            targeted_artifact_reads=len(artifact_dirs),
        ):
            snapshot = scan_agent_artifact_dirs(
                sase_projects_dir(),
                artifact_dirs,
                AgentArtifactScanOptionsWire(include_prompt_step_markers=False),
            )
    records_by_dir: dict[str, AgentArtifactRecordWire] = {}
    records_by_name: dict[str, AgentArtifactRecordWire] = {}
    for record in snapshot.records:
        records_by_dir[
            str(Path(str(record.artifact_dir)).expanduser().resolve(strict=False))
        ] = record
        meta = getattr(record, "agent_meta", None)
        name = getattr(meta, "name", None)
        if isinstance(name, str) and name:
            records_by_name[name] = record
    if own_clan is not None and not (
        task is not None
        and is_task_clan_generation(
            snapshot.records, task, generation=own_clan.get("clan_generation")
        )
    ):
        return None
    for index, (slot, _owner) in enumerate(owners):
        artifact_key = str(
            Path(artifact_dirs[index]).expanduser().resolve(strict=False)
        )
        matched = records_by_dir.get(artifact_key) or records_by_name.get(
            slot.owner_name
        )
        if matched is None:
            return None
        if task is not None:
            ownership = targeted_task_ownership(matched, snapshot.records, task.task_id)
            # A worker may hold the task's own name without naming the bead.
            if ownership == "foreign" or (
                ownership == "unknown" and slot.task_role != "worker"
            ):
                return None
        try:
            classified = classify_artifact_record(
                slot,
                matched,
                owner_name=slot.owner_name,
                bead_assignees=bead_assignees,
                membership="registry",
                view=view,
            )
        except ForcedReuseCleanupError:
            return None
        if not classified.preserved:
            return None
        targets.append(classified)
    return BeadWorkLaunchSelection(
        slots=slots,
        targets=tuple(targets),
        launch_names=frozenset(),
        task=task,
    )


def _lookup_slot_owners(
    slots: tuple[BeadWorkSlot, ...],
    snapshot: RegisteredNameReservationSnapshot,
) -> dict[str, dict[str, object] | None]:
    """Look up each distinct slot owner once against *snapshot*."""
    owners: dict[str, dict[str, object] | None] = {}
    for slot in slots:
        if slot.owner_name in owners:
            continue
        owners[slot.owner_name] = snapshot.lookup(slot.owner_name)
    return owners


def _drifted_owner_names(
    slots: tuple[BeadWorkSlot, ...],
    *,
    view: OwnerRecordLookup,
    owner_by_name: dict[str, dict[str, object] | None],
) -> tuple[str, ...]:
    """Return owner names present in artifacts but missing from the registry."""
    drifted: list[str] = []
    seen: set[str] = set()
    for slot in slots:
        if slot.owner_name in seen:
            continue
        if owner_by_name.get(slot.owner_name) is not None:
            continue
        records = view.records_for_agent_name(slot.owner_name)
        if not records:
            continue
        seen.add(slot.owner_name)
        drifted.append(slot.owner_name)
    return tuple(sorted(drifted))
