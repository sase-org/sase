"""Guarded execution of a confirmed bead-work cleanup selection."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from sase.bead._cli_work_cleanup_targets_views import normalized_path_key
from sase.bead.cli_work_cleanup_holds import held_cleanup_target
from sase.bead.cli_work_cleanup_selection import select_bead_work_launch
from sase.bead.cli_work_cleanup_types import (
    BeadWorkLaunchSelection,
    BeadWorkSlot,
    CleanupTarget,
    format_blocked_cleanup_error,
)
from sase.bead.cli_work_name_cleanup import (
    ForcedReuseCleanupError,
    StaleCleanupPreviewError,
    release_stale_containers,
    wipe_force_reuse_owners,
)

if TYPE_CHECKING:
    from sase.agent.launch_timing import LaunchTimingRecorder
    from sase.agent.names._wipe_attempt import WipeAttempt
    from sase.core.agent_scan_wire import AgentArtifactRecordWire


def prepare_selected_bead_work_force_reuse(
    query: str,
    *,
    selection: BeadWorkLaunchSelection,
    bead_assignees: dict[str, str],
    timer: LaunchTimingRecorder | None = None,
    attempt: WipeAttempt | None = None,
    stop_ranks: Mapping[str, int] | None = None,
) -> str:
    """Guardedly clean only the replacement owners selected for bead work.

    *attempt* collects what the cleanup did, also when it fails. *stop_ranks*
    orders the slots: an agent is stopped only once the slots with a lower rank
    are clear, so that nothing stops an agent that will not be replaced.

    Raises :class:`StaleCleanupPreviewError` if a new preview may help.
    """
    from sase.agent.launch_validation import (
        force_reuse_owner_names,
        rewrite_force_reuse_name_directives,
    )
    from sase.agent.multi_prompt import split_segments_protecting_fences

    segments = split_segments_protecting_fences(query) if query else []
    directive_names = set(force_reuse_owner_names(segments))
    if directive_names != set(selection.launch_names):
        raise ForcedReuseCleanupError(
            "rendered bead-work prompt force-reuse names "
            f"{sorted(directive_names)} do not match the selected launch names "
            f"{sorted(selection.launch_names)}; aborting forced reuse cleanup"
        )

    if selection.blocked_targets:
        raise ForcedReuseCleanupError(
            format_blocked_cleanup_error(selection.blocked_targets)
        )

    _verify_ownership_facts(selection)
    # Verify every destructive target before wiping any of them: a stale
    # target discovered mid-loop must not leave earlier targets already
    # wiped with nothing relaunched in their place.
    destructive_targets = selection.destructive_targets
    for index, target in enumerate(destructive_targets, start=1):
        if timer is None:
            _verify_cleanup_target_still_selected(
                target,
                selection=selection,
                bead_assignees=bead_assignees,
            )
        else:
            with timer.stage(
                "target_revalidation",
                completed_owners=index - 1,
                total_owners=len(destructive_targets),
                owner_name=target.name,
            ):
                _verify_cleanup_target_still_selected(
                    target,
                    selection=selection,
                    bead_assignees=bead_assignees,
                    timer=timer,
                )

    recording: AbstractContextManager[object] = nullcontext()
    if attempt is not None:
        from sase.agent.names._wipe_attempt import recording_wipes

        attempt.changed = None
        attempt.stop_ranks = _path_ranks(destructive_targets, stop_ranks or {})
        attempt.before_stop = _waiter_check(selection, bead_assignees)
        recording = recording_wipes(attempt)
    try:
        with recording:
            if timer is None:
                _apply_cleanup_targets(destructive_targets)
            else:
                with timer.stage(
                    "process_cleanup",
                    completed_owners=0,
                    total_owners=len(destructive_targets),
                    action="batch",
                ):
                    _apply_cleanup_targets(destructive_targets, timer=timer)
    except ForcedReuseCleanupError as exc:
        if attempt is not None and attempt.changed is not None:
            raise StaleCleanupPreviewError(attempt.changed) from exc
        completed = getattr(exc, "completed_names", ())
        if not completed:
            raise
        error = ForcedReuseCleanupError(
            f"{exc}; bead-work cleanup already wiped "
            f"{', '.join(completed)} before this failure, so the "
            "epic now has no live agent for those owners until this is rerun"
        )
        error.failures = exc.failures
        raise error from exc
    return rewrite_force_reuse_name_directives(query)


def revalidate_bead_work_launch_selection(
    previous: BeadWorkLaunchSelection,
    *,
    bead_assignees: dict[str, str],
    timer: LaunchTimingRecorder | None = None,
    allow_blocked: bool = False,
) -> BeadWorkLaunchSelection:
    """Rescan owners and ensure cleanup does not broaden after confirmation.

    With *allow_blocked* the caller deals with the blocked targets.
    """
    current = select_bead_work_launch(
        slots=previous.slots,
        bead_assignees=bead_assignees,
        timer=timer,
        task=previous.task,
    )
    if current.blocked_targets and not allow_blocked:
        raise ForcedReuseCleanupError(
            format_blocked_cleanup_error(current.blocked_targets)
        )

    previous_targets = {
        _target_stability_key(target): target for target in previous.targets
    }
    for target in current.targets:
        if target.blocked:
            continue
        if target.preserved:
            # Its owner is kept and its replacement segment drops, so this is
            # safe even for a new owner: a waiting agent that started running,
            # or a held one that was continued since the preview.
            continue
        prior = previous_targets.get(_target_stability_key(target))
        if prior is None:
            raise StaleCleanupPreviewError(
                "bead-work owner changed after cleanup preview; rerun to review "
                f"the new owner for {target.name}"
            )
        if target.destructive and not prior.destructive:
            raise StaleCleanupPreviewError(
                "bead-work cleanup would become destructive after preview; "
                f"rerun to review {target.name}"
            )
        if target.destructive and (
            target.artifacts_dir != prior.artifacts_dir
            or target.generation != prior.generation
            or target.expected_bead_id != prior.expected_bead_id
            or target.stored_copies != prior.stored_copies
        ):
            raise StaleCleanupPreviewError(
                "bead-work cleanup target changed after preview; rerun to "
                f"review {target.name}"
            )
        if target.destructive and target.action != prior.action:
            raise StaleCleanupPreviewError(
                "bead-work cleanup action changed after preview; rerun to "
                f"review {target.name}"
            )
        if target.destructive and target.evidence != prior.evidence:
            raise ForcedReuseCleanupError(
                "bead-work cleanup target changed its owner after preview; rerun "
                f"to review {target.name}"
            )
    return current


def _target_stability_key(
    target: CleanupTarget,
) -> tuple[str, str, str, str, str]:
    return (
        target.slot_id,
        target.name,
        target.expected_bead_id,
        target.artifacts_dir,
        target.generation,
    )


def _verify_ownership_facts(selection: BeadWorkLaunchSelection) -> None:
    """Refuse a task's cleanup when anything that proves its ownership changed.

    A member can depend on what another one records, so checking only the targets
    is not enough.
    """
    if not selection.ownership or not selection.destructive_targets:
        return
    from sase.bead.cli_work_cleanup_targets import ownership_evidence

    current = {
        normalized_path_key(record.artifact_dir): ownership_evidence(record)
        for record in _scan_cleanup_target_artifacts(
            [artifacts_dir for artifacts_dir, _facts in selection.ownership]
        )
    }
    for artifacts_dir, facts in selection.ownership:
        if current.get(normalized_path_key(artifacts_dir)) != facts:
            raise ForcedReuseCleanupError(
                f"the owner recorded at {artifacts_dir} changed after the cleanup "
                "was reviewed; rerun to review it again"
            )


def _verify_cleanup_target_still_selected(
    target: CleanupTarget,
    *,
    selection: BeadWorkLaunchSelection,
    bead_assignees: dict[str, str],
    timer: LaunchTimingRecorder | None = None,
) -> None:
    del timer
    slot = next(
        (item for item in selection.slots if item.slot_id == target.slot_id),
        None,
    )
    if target.evidence and target.action == "RELEASE":
        # The name of a clan whose members this same batch removes first. The
        # wipe refuses it if anything else has taken the name by then.
        return
    if slot is None:
        raise ForcedReuseCleanupError(
            f"bead-work cleanup target {target.name} is no longer eligible for "
            "destructive cleanup"
        )
    matching = _fresh_cleanup_target(target, slot=slot, bead_assignees=bead_assignees)
    if matching is None or not matching.destructive:
        raise StaleCleanupPreviewError(
            f"bead-work cleanup target {target.name} is no longer eligible for "
            "destructive cleanup"
        )
    if (
        matching.action != target.action
        or matching.current_state != target.current_state
        or matching.artifacts_dir != target.artifacts_dir
        or matching.generation != target.generation
    ):
        raise StaleCleanupPreviewError(
            f"bead-work cleanup target {target.name} changed before wipe; rerun"
        )


def _fresh_cleanup_target(
    target: CleanupTarget,
    *,
    slot: BeadWorkSlot,
    bead_assignees: dict[str, str],
) -> CleanupTarget | None:
    from sase.bead.cli_work_cleanup_targets import (
        TargetedOwnerLookup,
        classify_artifact_record,
        classify_stale_registry_owner,
        fresh_owned_target,
        lookup_registry_entry_without_rebuild,
        ownership_evidence,
    )
    from sase.core.agent_identity_facade import AgentIdentitySnapshot

    view = TargetedOwnerLookup(identity=AgentIdentitySnapshot.current())
    held = held_cleanup_target(slot, owner_name=slot.owner_name, identity=view.identity)
    if held is not None:
        return held
    if target.artifacts_dir:
        record = _scan_cleanup_target_artifact(target.artifacts_dir)
        if record is None:
            return None
        if target.evidence and ownership_evidence(record) != target.evidence:
            raise ForcedReuseCleanupError(
                f"bead-work cleanup target {target.name} changed its owner after "
                "preview and is no longer eligible for destructive cleanup"
            )
        membership: Literal["registry", "session"] = (
            "session" if slot.owner_name != target.name else "registry"
        )
        try:
            if target.whole_group:
                return fresh_owned_target(target, record, slot=slot, view=view)
            return classify_artifact_record(
                slot,
                record,
                owner_name=target.name,
                bead_assignees=bead_assignees,
                membership=membership,
                view=view,
            )
        except ForcedReuseCleanupError:
            return None

    owner = lookup_registry_entry_without_rebuild(target.name, identity=view.identity)
    if owner is None:
        return None
    artifacts_dir = owner.get("artifacts_dir")
    if isinstance(artifacts_dir, str) and artifacts_dir:
        # Planned boot-failure reservations keep an artifacts_dir pointer
        # after the directory is gone. Abort only when a concrete artifact
        # appeared after the stale-registry preview.
        if _scan_cleanup_target_artifact(artifacts_dir) is not None:
            return None
    if target.action == "RELEASE":
        return target
    return classify_stale_registry_owner(
        slot, owner, bead_assignees=bead_assignees, view=view
    )


def _scan_cleanup_target_artifact(
    artifacts_dir: str,
) -> AgentArtifactRecordWire | None:
    records = _scan_cleanup_target_artifacts([artifacts_dir])
    return records[0] if records else None


def _scan_cleanup_target_artifacts(
    artifacts_dirs: list[str],
) -> tuple[AgentArtifactRecordWire, ...]:
    from sase.core.agent_scan_facade import scan_agent_artifact_dirs
    from sase.core.agent_scan_wire import AgentArtifactScanOptionsWire
    from sase.core.paths import sase_projects_dir

    snapshot = scan_agent_artifact_dirs(
        sase_projects_dir(),
        artifacts_dirs,
        AgentArtifactScanOptionsWire(include_prompt_step_markers=False),
    )
    return tuple(snapshot.records)


def _apply_cleanup_targets(
    targets: Sequence[CleanupTarget],
    *,
    timer: LaunchTimingRecorder | None = None,
) -> None:
    wipe_names = tuple(
        dict.fromkeys(target.name for target in targets if target.action != "RELEASE")
    )
    release_targets = tuple(
        (_release_container_name(target), _release_container_kind(target))
        for target in targets
        if target.action == "RELEASE"
    )
    # Nothing that the preview did not list is ever removed.
    approved = _approved_wipe_paths(targets)
    if timer is None:
        _apply_cleanup_batches(wipe_names, release_targets, approved)
        return

    with timer.stage("closure_planning", total_owners=len(wipe_names)):
        with timer.stage("index_maintenance", total_owners=len(targets)):
            _apply_cleanup_batches(wipe_names, release_targets, approved)


def _path_ranks(
    targets: Sequence[CleanupTarget], stop_ranks: Mapping[str, int]
) -> dict[Path, int]:
    return {
        Path(normalized_path_key(target.artifacts_dir)): stop_ranks[target.slot_id]
        for target in targets
        if target.artifacts_dir and target.slot_id in stop_ranks
    }


def _waiter_check(
    selection: BeadWorkLaunchSelection, bead_assignees: dict[str, str]
) -> Callable[[Collection[Path]], None]:
    """Return a check that a waiting agent did not start since it was approved."""
    waiters = {
        Path(normalized_path_key(target.artifacts_dir)): target
        for target in selection.destructive_targets
        if target.action == "KILL" and target.artifacts_dir
    }

    def check(paths: Collection[Path]) -> None:
        from sase.agent.names._wipe_attempt import WipeTargetChangedError

        for path in sorted(waiters.keys() & set(paths)):
            try:
                _verify_cleanup_target_still_selected(
                    waiters[path], selection=selection, bead_assignees=bead_assignees
                )
            except StaleCleanupPreviewError as exc:
                raise WipeTargetChangedError(str(exc)) from exc

    return check


def _approved_wipe_paths(
    targets: Sequence[CleanupTarget],
) -> dict[str, frozenset[str]]:
    """Return what each target of a launch may remove.

    A wipe also follows retry and parent links. Here it must stop at the turns
    and the stored copies that the cleanup lists.
    """
    listed = frozenset(
        path
        for target in targets
        for path in (
            target.artifacts_dir,
            target.bundle_path,
            *target.stored_copies,
        )
        if path
    )
    return {target.name: listed for target in targets}


def _apply_cleanup_batches(
    wipe_names: tuple[str, ...],
    release_targets: tuple[tuple[str, Literal["session", "clan"]], ...],
    approved: dict[str, frozenset[str]],
) -> None:
    limits: dict[str, Any] = {"approved_dirs": approved} if approved else {}
    if wipe_names:
        wipe_force_reuse_owners(wipe_names, allow_container_skip=False, **limits)
    if release_targets:
        release_stale_containers(release_targets, **limits)


def _release_container_name(target: CleanupTarget) -> str:
    return target.name


def _release_container_kind(target: CleanupTarget) -> Literal["session", "clan"]:
    return "clan" if "clan" in target.detail else "session"
