"""Save a turn's unfinished work around a stop.

The order that every stop follows:

1. :func:`prepare_save` holds the workspace and saves what is in it.
2. Recheck the target. If it may no longer be stopped, :func:`undo_save`.
3. Stop it, and make sure that it is dead.
4. :func:`finish_save` saves what changed until then, and only then gives the
   workspace back. If something could not be saved, the workspace is kept.

Every step can be repeated, by this process or by another one after a crash.
:func:`repair_saves` finishes what earlier stops of a project left behind.

Nothing here stops anybody, and what it records allows nobody else to.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from sase.agent.bead_cancel import bead_cancel_facts, canceled_bead_reason
from sase.agent.bead_stop.checkouts import turn_checkouts
from sase.agent.bead_stop.report import SavedRepo
from sase.agent.bead_stop.saved_work import (
    ClaimKey,
    SaveBusyError,
    SavedWork,
    forget_saved_work,
    read_saved_work,
    saving,
    write_saved_work,
)
from sase.agent.bead_stop.settle import record_stopped, surviving_processes
from sase.agent.bead_stop.targets import TurnTarget
from sase.agent.bead_stop.turn_facts import (
    MONITOR_CANCELED_FIELD,
    ProjectMarkers,
    TurnFacts,
    TurnIdentity,
    read_turn,
)
from sase.running_field import WorkspaceClaim
from sase.turns._workspace_retention.types import WorkspaceRetentionOwner
from sase.turns.stop_hold import (
    claim_owner,
    current_claim,
    end_stop_hold,
    lift_stop_hold,
    place_stop_hold,
    read_stop_hold,
)

_logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SaveResult:
    """What one step did, and whether the stop may go on."""

    ok: bool
    """The step is done. Otherwise nothing was lost, but it has to be repeated;
    ``reason`` says why."""

    reason: str | None = None
    saved: tuple[SavedRepo, ...] = ()
    errors: tuple[str, ...] = ()
    """What could not be saved. This alone never makes a step fail."""

    survivor_pids: tuple[int, ...] = ()
    """What still runs, and has to be stopped before the step is repeated."""

    retained_workspace: int | None = None
    """The workspace that stays claimed on purpose."""


def prepare_save(target: TurnTarget) -> SaveResult:
    """Hold the turn's workspace and save what is in it so far.

    Send no signal unless the result is ``ok``. It is even if some work could
    not be saved: the workspace then stays, whatever happens to the turn.

    A turn without a workspace claim, such as one in the home directory, has
    nothing that could be given away, so nothing is held or saved for it.
    """
    identity, verdict = target.turn.identity, target.verdict
    bead_id, event_id = verdict.canceled_bead_id, verdict.close_event_id
    if verdict.kind != "stop" or bead_id is None or event_id is None:
        return SaveResult(False, "no cancel covers this turn")
    if identity.claim is None:
        return SaveResult(True)
    work = SavedWork(
        claim=identity.claim,
        process_identity=identity.process_identity,
        canceled_bead_id=bead_id,
        close_event_id=event_id,
    )
    return _exclusively(identity, lambda: _prepare(target.turn, work))


def finish_save(identity: TurnIdentity) -> SaveResult:
    """Save the stopped turn's last changes, then give its workspace back.

    Call it once the turn is dead. It makes sure of that itself, and changes
    nothing while anything of the turn still runs. Only the exact claim that
    was held is ever released. The workspace stays claimed when something could
    not be saved or when something else had pinned it before.
    """
    return _with_record(identity, _finish)


def undo_save(identity: TurnIdentity) -> SaveResult:
    """Give a turn that may go on its workspace claim back as it was.

    Not ``ok`` if the turn ended in the meantime. Nobody else gives its
    workspace back then, so finish the save instead.
    """
    return _with_record(identity, _undo)


def repair_saves(
    project: str, *, beads_dir: Path | None = None
) -> dict[str, SaveResult]:
    """Finish or take back every save in *project* that was interrupted.

    Goes by the held workspaces, so it needs no canceled bead and also finds
    turns whose bead was reopened since. Returns the results by turn directory.

    A turn that still runs keeps its hold and is reported as not ``ok``, unless
    it may go on: nobody told it to stop, and the cancel is gone or came too
    late. *beads_dir* is the bead store that says so.
    """
    markers = ProjectMarkers(project)
    results = {}
    for claim in markers.claims:
        owner = claim_owner(markers.project_file, claim)
        hold = None if owner is None else read_stop_hold(owner)
        if hold is None:
            continue
        try:
            results[hold.turn_dir] = _repair(hold.turn_dir, markers, beads_dir)
        except Exception as exc:  # noqa: BLE001 - the other turns still count.
            _logger.warning("Could not repair %s", hold.turn_dir, exc_info=True)
            results[hold.turn_dir] = SaveResult(
                False, f"its save could not be finished: {exc}"
            )
    return results


def _repair(
    turn_dir: str, markers: ProjectMarkers, beads_dir: Path | None
) -> SaveResult:
    turn = read_turn(turn_dir, markers)
    if turn is None or turn.saved_work is None:
        return SaveResult(False, "the turn that held the workspace is gone")
    if turn.stopping and not surviving_processes(turn):
        # A runner that had to be killed cannot say itself that it ended.
        record_stopped(turn, markers)
    elif _may_go_on(turn, turn.saved_work, beads_dir):
        undone = undo_save(turn.identity)
        if undone.ok:
            return undone
    return finish_save(turn.identity)


def _may_go_on(turn: TurnFacts, work: SavedWork, beads_dir: Path | None) -> bool:
    """Return whether a turn that is held has no stop to expect any more."""
    from sase.bead.store_locator import canonical_beads_dir_for_project

    was_told = turn.stopping or MONITOR_CANCELED_FIELD in turn.meta
    if turn.settled or turn.hijacked or was_told:
        return False
    if turn.finishing:
        return True
    store = beads_dir or canonical_beads_dir_for_project(turn.identity.project)
    if store is None:
        return False
    beads = bead_cancel_facts(store, [work.canceled_bead_id])
    closes = [
        bead["close"] for bead in beads if bead["issue_id"] == work.canceled_bead_id
    ]
    # A store without the bead says nothing about it.
    return bool(closes) and all(
        close is None or close["event_id"] != work.close_event_id for close in closes
    )


def _with_record(
    identity: TurnIdentity, step: Callable[[TurnIdentity, SavedWork], SaveResult]
) -> SaveResult:
    """Run *step* on what was recorded. Without a record there is nothing to do."""
    if read_saved_work(identity.artifacts_dir) is None:
        return SaveResult(True)

    def locked() -> SaveResult:
        work = read_saved_work(identity.artifacts_dir)
        return SaveResult(True) if work is None else step(identity, work)

    return _exclusively(identity, locked)


def _exclusively(identity: TurnIdentity, step: Callable[[], SaveResult]) -> SaveResult:
    """Run *step* unless another call saves the same turn's work right now."""
    try:
        with saving(identity.artifacts_dir):
            return step()
    except SaveBusyError as exc:
        return SaveResult(False, str(exc))
    except Exception as exc:  # noqa: BLE001 - any doubt keeps the workspace.
        _logger.warning(
            "Could not save the work of %s", identity.artifacts_dir, exc_info=True
        )
        return SaveResult(False, f"its work could not be saved: {exc}")


def _prepare(turn: TurnFacts, work: SavedWork) -> SaveResult:
    turn_dir = turn.identity.artifacts_dir
    owner = _owner(turn.identity.project, work.claim)
    earlier = read_saved_work(turn_dir)
    if earlier is not None:
        work = replace(work, snapshots=earlier.snapshots)
    # The record comes first: it is what finds the claim again once the process
    # that connects it with this turn is gone.
    write_saved_work(turn_dir, work)
    error = place_stop_hold(owner, turn_dir)
    if error is not None:
        if earlier is None:
            forget_saved_work(turn_dir)
        else:
            write_saved_work(turn_dir, earlier)
        return SaveResult(False, error)
    try:
        work, _owner_now = _capture(turn, owner, work)
    except Exception as exc:  # noqa: BLE001 - the workspace is held already.
        work = replace(work, errors=(f"its work could not be saved: {exc}",))
    return _result(work)


def _finish(identity: TurnIdentity, work: SavedWork) -> SaveResult:
    from sase.core.workspace_retention import DISPOSITION_OWNERSHIP_MOVED
    from sase.turns import workspace_retention

    turn_dir = identity.artifacts_dir
    owner = _owner(identity.project, work.claim)
    claim, hold = current_claim(owner), read_stop_hold(owner)
    if work.finished and hold is None:
        return _result(work, claim)
    if claim is None:
        # Whoever has the workspace now may be working in it, so look no more.
        if not work.finished:
            lost = (
                f"workspace #{owner.workspace_num} was given away "
                "before its last changes could be saved"
            )
            work = replace(work, finished=True, errors=(*work.errors, lost))
            write_saved_work(turn_dir, work)
        end_stop_hold(owner)
        return _result(work)

    turn = read_turn(turn_dir, ProjectMarkers(identity.project))
    if turn is None or turn.identity.process_identity != work.process_identity:
        return SaveResult(False, "another turn occupies its directory now")
    running, survivors = _still_running(turn, owner)
    if running is not None:
        return replace(_result(work), ok=False, reason=running, survivor_pids=survivors)
    if turn.hijacked:
        # The person who took the turn over decides about the workspace.
        write_saved_work(turn_dir, replace(work, finished=True))
        end_stop_hold(owner)
        return _result(work, claim)

    # An attempt that died early may have left the claim unprotected.
    error = place_stop_hold(owner, turn_dir)
    if error is not None:
        return SaveResult(False, error)
    work, owner = _capture(turn, owner, work)
    work = replace(work, finished=True)
    write_saved_work(turn_dir, work)
    hold = read_stop_hold(owner)
    if hold is None or not hold.keeps_workspace:
        settled = workspace_retention.settle_saved_workspace(owner, errors=work.errors)
        if settled.disposition == DISPOSITION_OWNERSHIP_MOVED and current_claim(owner):
            return replace(_result(work), ok=False, reason=settled.reason)
    end_stop_hold(owner)
    return _result(work, current_claim(owner))


def _undo(identity: TurnIdentity, work: SavedWork) -> SaveResult:
    turn_dir = identity.artifacts_dir
    if work.finished:
        return replace(_result(work), ok=False, reason="its save already finished")
    turn = read_turn(turn_dir, ProjectMarkers(identity.project))
    ended = turn is not None and turn.settled and not turn.alive
    if ended or not lift_stop_hold(_owner(identity.project, work.claim)):
        return replace(_result(work), ok=False, reason="it ended in the meantime")
    forget_saved_work(turn_dir)
    return SaveResult(True)


def _capture(
    turn: TurnFacts, owner: WorkspaceRetentionOwner, work: SavedWork
) -> tuple[SavedWork, WorkspaceRetentionOwner]:
    """Bring the snapshots of the turn's repositories up to date.

    Each one is recorded as soon as it exists, so neither a later failure nor a
    crash loses it. Also returns *owner* with the checkouts that were read.
    """
    from sase.workspace_provider.repo_snapshot import refresh_repo_snapshot

    turn_dir = turn.identity.artifacts_dir
    reason = canceled_bead_reason(work.canceled_bead_id)
    found = turn_checkouts(turn, owner.project_file, owner.workspace_num)
    snapshots = {snapshot.repo: snapshot for snapshot in work.snapshots}
    errors = list(found.errors)
    for repo in found.repos:
        try:
            snapshot = refresh_repo_snapshot(
                repo.path,
                snapshots.get(repo.path),
                workspace_dir=found.checkout or repo.path,
                workspace_num=owner.workspace_num,
                label=f"bead-cancel-{turn.name}",
                reason=reason,
                notify=False,
            )
        except Exception as exc:  # noqa: BLE001 - save the others all the same.
            errors.append(f"{repo.path}: {exc}")
            continue
        if snapshot is not None and snapshot != snapshots.get(repo.path):
            snapshots[repo.path] = snapshot
            work = replace(work, snapshots=tuple(snapshots.values()))
            write_saved_work(turn_dir, work)
    work = replace(work, errors=tuple(errors))
    write_saved_work(turn_dir, work)
    return work, replace(
        owner,
        checkout_dir=found.checkout,
        repos=found.repos,
        origin_repo_ids=tuple(repo.repo_id for repo in found.repos),
        turn_id=turn.name,
        terminal_reason=reason,
    )


def _still_running(
    turn: TurnFacts, owner: WorkspaceRetentionOwner
) -> tuple[str | None, tuple[int, ...]]:
    """Return why the turn may still write to its workspace, and which PIDs."""
    from sase.agent.user_kill import surviving_agent_processes
    from sase.monitor_interrupt import unconfirmed_stop_error

    unconfirmed = unconfirmed_stop_error(turn.meta)
    if unconfirmed is not None:
        return unconfirmed, ()
    if turn.identity.gate_id is None:
        pid, process_dir = turn.identity.pid or owner.pid, turn.identity.artifacts_dir
    else:
        # A gate has no process. The claim still names the turn that opened it.
        pid, process_dir = owner.pid, gate_creator_dir(turn)
    survivors = surviving_agent_processes(pid, artifacts_dir=process_dir)
    unfinished_run = None
    if turn.identity.monitor_id is not None:
        from sase.monitor.leftovers import joined_run_error, leftover_pids

        leftovers = leftover_pids(turn.identity.artifacts_dir, turn.meta)
        survivors = tuple(sorted({*survivors, *leftovers}))
        unfinished_run = joined_run_error(turn.meta, stop=False)
    if turn.alive or survivors:
        return "it is still running", survivors
    if not turn.settled:
        return "it has not ended yet", ()
    return unfinished_run, ()


def gate_creator_dir(turn: TurnFacts) -> str:
    from sase.core.agent_artifact_paths import (
        ACE_RUN_WORKFLOW_DIR,
        resolve_agent_artifact_timestamp_path,
    )

    for name in ("gate_creator_claim_artifacts_timestamp", "parent_timestamp"):
        timestamp = turn.meta.get(name)
        if isinstance(timestamp, str) and timestamp:
            path = resolve_agent_artifact_timestamp_path(
                turn.identity.project, ACE_RUN_WORKFLOW_DIR, timestamp
            )
            if path.is_dir():
                return str(path)
    return turn.identity.artifacts_dir


def _owner(project: str, key: ClaimKey) -> WorkspaceRetentionOwner:
    from sase.workflows.utils import get_project_file_path

    workspace_num, workflow, patch, pid, timestamp = key
    owner = claim_owner(
        get_project_file_path(project),
        WorkspaceClaim(workspace_num, workflow, patch, pid, timestamp),
    )
    if owner is None:
        raise ValueError(f"nobody known holds workspace #{workspace_num}")
    return owner


def _result(work: SavedWork, claim: WorkspaceClaim | None = None) -> SaveResult:
    return SaveResult(
        True,
        saved=work.repos,
        errors=work.errors,
        retained_workspace=None if claim is None else claim.workspace_num,
    )


__all__ = [
    "SaveResult",
    "finish_save",
    "gate_creator_dir",
    "prepare_save",
    "repair_saves",
    "undo_save",
]
