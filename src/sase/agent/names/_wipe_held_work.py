"""Save the unfinished work of the turns a wipe deletes, then free their workspaces.

A turn that ended can still hold its workspace, because files in it are not
committed. Deleting the turn would leave a claim that nobody can settle, and
freeing the workspace unseen would lose the files. So the order is:

1. :meth:`HeldWork.check` before anybody is stopped: may each claim go at all?
2. :meth:`HeldWork.save` once a turn is dead: snapshot every repository.
3. :meth:`HeldWork.release` right before the removal: check and save again, then
   give back exactly the claims that were looked at.

A claim whose work cannot be saved stays, and so does its turn. The one
exception is an ordinary turn whose files all lie in a known checkout: preparing
that workspace for its next user saves them or refuses, as it always did.
"""

from __future__ import annotations

import time
from collections.abc import Collection, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from ._wipe_attempt import (
    WipeAttempt,
    WipeBlockedError,
    WipeFailure,
    WipeSavedWork,
    blaming,
)
from ._wipe_payload import project_dir_from_artifact

if TYPE_CHECKING:
    from sase.agent.bead_stop.turn_facts import ProjectMarkers, TurnFacts
    from sase.running_field import WorkspaceClaim
    from sase.turns._workspace_retention.types import WorkspaceRetentionOwner

    from ._wipe_monitors import MonitorTarget
    from ._wipe_plan import WipePlan

_EXIT_WAIT_SECONDS = 2.0
_REPLACED = "its agent was replaced by a relaunch"


@dataclass
class _HeldClaim:
    """One numbered workspace claim whose turn is about to be deleted."""

    path: Path
    turn: TurnFacts
    owner: WorkspaceRetentionOwner
    is_monitor: bool
    must_save: bool
    """The claim protects the work, so it only goes once everything is saved."""

    gone: bool = False
    """The turn's own process gave the workspace back."""

    unsaved: str | None = None
    """What could not be saved, but stays safe in the checkout."""

    @property
    def workspace(self) -> str:
        return f"workspace #{self.owner.workspace_num}"


class HeldWork:
    """The numbered workspace claims of every turn in one wipe plan."""

    def __init__(
        self,
        plan: WipePlan,
        monitors: dict[Path, MonitorTarget],
        attempt: WipeAttempt,
    ) -> None:
        """Find the claims. Raise when any of them cannot be judged."""
        self._monitors = monitors
        self._attempt = attempt
        self._claims: list[_HeldClaim] = []
        self._turns: dict[Path, TurnFacts] = {}
        paths: dict[str, dict[Path, Path]] = {}
        for path in sorted(plan.artifact_dirs):
            project_dir = project_dir_from_artifact(path)
            if project_dir is not None and project_dir.name != "home":
                paths.setdefault(project_dir.name, {})[path.resolve()] = path
        failures: list[WipeFailure] = []
        for project, by_resolved in paths.items():
            failures.extend(self._find(project, by_resolved))
        if failures:
            raise WipeBlockedError(failures)

    @contextmanager
    def locked(self) -> Iterator[None]:
        """Keep a cancel from saving the same work at the same time."""
        from sase.agent.bead_stop.saved_work import SaveBusyError, saving

        with ExitStack() as locks:
            taken: set[str] = set()
            for held in self._claims:
                for directory in self._work_dirs(held):
                    if directory in taken or not Path(directory).is_dir():
                        continue
                    taken.add(directory)
                    with blaming(held.turn.name, held.path):
                        try:
                            locks.enter_context(saving(directory))
                        except SaveBusyError as exc:
                            raise ValueError(
                                "a cancel is still saving its work"
                            ) from exc
            yield

    def check(self) -> None:
        """Refuse claims that somebody else still decides about."""
        from sase.agent.bead_stop.turn_facts import ProjectMarkers

        markers: dict[str, ProjectMarkers] = {}
        failures: list[WipeFailure] = []
        for held in self._claims:
            project = held.turn.identity.project
            if project not in markers:
                markers[project] = ProjectMarkers(project)
            try:
                with blaming(held.turn.name, held.path):
                    if not self._is_gone(held):
                        self._check_custody(held, markers[project])
            except WipeBlockedError as exc:
                failures.extend(exc.failures)
        if failures:
            raise WipeBlockedError(failures)

    def save(self, paths: Collection[Path]) -> None:
        """Save the work of the dead turns in *paths*.

        Tries all of them, so one that fails hides neither the others' failures
        nor their snapshots.
        """
        failures: list[WipeFailure] = []
        for held in self._claims:
            if held.path not in paths or self._is_gone(held):
                continue
            try:
                with blaming(held.turn.name, held.path):
                    self._check_writers(held)
                    self._save(held)
            except WipeBlockedError as exc:
                failures.extend(exc.failures)
        if failures:
            raise WipeBlockedError(failures)

    def release(self) -> None:
        """Give the workspaces back, now that nothing else can stop the wipe."""
        self.check()
        self.save([held.path for held in self._claims])
        for held in self._claims:
            with blaming(held.turn.name, held.path):
                if not self._is_gone(held):
                    self._release(held)

    # --- Finding the claims -------------------------------------------------

    def _find(self, project: str, paths: dict[Path, Path]) -> Iterator[WipeFailure]:
        from sase.agent.bead_stop.turn_facts import ProjectMarkers, TurnUnreadableError
        from sase.agent.bead_stop.turn_facts import read_turn

        try:
            markers = ProjectMarkers(project)
        except OSError as exc:
            raise ValueError(
                f"the workspace claims of project {project} could not be read: {exc}"
            ) from exc
        numbered = [claim for claim in markers.claims if claim.workspace_num > 0]
        owned = [
            (claim, owner, path)
            for claim in numbered
            if (found := _owner_in_plan(markers.project_file, claim, paths)) is not None
            for owner, path in (found,)
        ]
        if not owned:
            return
        unreadable: dict[Path, str] = {}
        for path in paths.values():
            try:
                turn = read_turn(path, markers)
            except TurnUnreadableError as exc:
                unreadable[path] = str(exc)
                continue
            if turn is not None:
                self._turns[path] = turn
        for claim, owner, path in owned:
            monitor = self._monitors.get(path)
            is_monitor = monitor is not None or _is_monitor_claim(claim)
            turn = self._turns.get(path)
            name = path.name if turn is None else turn.name
            if monitor is not None:
                name = str(monitor.meta.get("name") or name)
            workspace = f"workspace #{claim.workspace_num}"
            if is_monitor and (monitor is None or monitor.pid != claim.pid):
                reason = f"no verified monitor owns its claim on {workspace}"
                yield WipeFailure(name, str(path), reason)
                continue
            if turn is None and (
                is_monitor or claim.pinned or path in unreadable or _has_done(path)
            ):
                why = unreadable.get(path, "its metadata is gone")
                reason = f"{workspace} may hold its unfinished work, but {why}"
                yield WipeFailure(name, str(path), reason)
                continue
            if turn is None:
                turn = _turn_without_metadata(project, path, claim)
            self._claims.append(
                _HeldClaim(
                    path=path,
                    turn=replace(turn, name=name),
                    owner=replace(owner, turn_id=name, terminal_reason=_REPLACED),
                    is_monitor=is_monitor,
                    must_save=is_monitor or claim.pinned,
                )
            )

    def _work_dirs(self, held: _HeldClaim) -> Iterator[str]:
        """Return every turn directory whose save would cover this claim."""
        yield str(held.path)
        for turn in self._turns.values():
            if turn.identity.claim == held.turn.identity.claim is not None:
                yield turn.identity.artifacts_dir

    @staticmethod
    def _is_gone(held: _HeldClaim) -> bool:
        from sase.turns.stop_hold import current_claim

        if not held.gone:
            with blaming(held.turn.name, held.path):
                claim = current_claim(held.owner)
            held.gone = claim is None
            held.must_save = held.must_save or bool(claim and claim.pinned)
        return held.gone

    # --- Whether a claim may go ---------------------------------------------

    def _check_custody(self, held: _HeldClaim, markers: ProjectMarkers) -> None:
        from sase.agent.cut_off import turn_is_over
        from sase.agent.hijack.custody import matching_active_record
        from sase.monitor.restart_loss import followup_starter
        from sase.monitor_interrupt import unconfirmed_stop_error
        from sase.reboot.claims import RestartClaims
        from sase.turns.stop_hold import current_claim, read_stop_hold

        self._reread(held)
        meta = held.turn.meta
        claim = current_claim(held.owner)
        if markers.is_hijacked(str(held.path), meta) or (
            claim is not None
            and matching_active_record(held.owner.project_file, claim) is not None
        ):
            raise ValueError(f"{held.workspace} is under hijack custody")
        if self._has_open_gate(held):
            raise ValueError(f"its gate still needs {held.workspace}")
        if read_stop_hold(held.owner) is not None:
            raise ValueError("a cancel is still saving its work")
        if followup_starter(meta) == "recovery":
            raise ValueError(
                f"{held.workspace} is reserved for the agent that starts after "
                "the restart"
            )
        owner = RestartClaims().owner(
            held.path, held.turn.identity.process_identity or ""
        )
        if owner == "restart" and not turn_is_over(held.path):
            raise ValueError("it comes back by itself after the restart")
        unconfirmed = unconfirmed_stop_error(meta)
        if unconfirmed is not None:
            raise ValueError(unconfirmed)

    def _has_open_gate(self, held: _HeldClaim) -> bool:
        timestamp = held.owner.artifacts_timestamp
        return any(
            turn.identity.gate_id is not None
            and not turn.settled
            and (
                turn.identity.timestamp == timestamp
                or turn.meta.get("gate_creator_claim_artifacts_timestamp") == timestamp
                or turn.meta.get("parent_timestamp") == timestamp
            )
            for turn in self._turns.values()
        )

    def _check_writers(self, held: _HeldClaim) -> None:
        """Refuse while anything of the turn can still write to the checkout."""
        from sase.agent.bead_stop.preserve import gate_creator_dir
        from sase.agent.user_kill import surviving_agent_processes
        from sase.monitor.leftovers import joined_run_error, leftover_pids
        from sase.monitor_interrupt import unconfirmed_stop_error

        self._reread(held)
        meta = held.turn.meta
        process_dir = (
            str(held.path)
            if held.turn.identity.gate_id is None
            else gate_creator_dir(held.turn)
        )
        deadline = time.monotonic() + _EXIT_WAIT_SECONDS
        while True:
            running = set(
                surviving_agent_processes(held.owner.pid, artifacts_dir=process_dir)
            )
            if held.is_monitor:
                running.update(leftover_pids(str(held.path), meta))
            if not running or time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        if running:
            pids = ", ".join(map(str, sorted(running)))
            raise ValueError(f"it can still write to {held.workspace} (PID {pids})")
        error = unconfirmed_stop_error(meta)
        if error is None and held.is_monitor:
            error = joined_run_error(meta, stop=False)
        if error is not None:
            raise ValueError(error)

    @staticmethod
    def _reread(held: _HeldClaim) -> None:
        """Take over what the turn recorded while it was stopped."""
        from sase.agent.bead_stop.turn_facts import ProjectMarkers, read_turn

        turn = read_turn(held.path, ProjectMarkers(held.turn.identity.project))
        if turn is not None:
            held.turn = replace(turn, name=held.turn.name)
        elif held.turn.meta:
            raise ValueError("its metadata disappeared during the cleanup")

    # --- Saving and releasing -----------------------------------------------

    def _save(self, held: _HeldClaim) -> None:
        from sase.agent.bead_stop.checkouts import turn_checkouts
        from sase.core.paths import is_under

        from ._wipe_snapshots import WorkSnapshots

        found = turn_checkouts(
            held.turn,
            held.owner.project_file,
            held.owner.workspace_num,
            replacing=True,
        )
        held.owner = replace(
            held.owner,
            checkout_dir=found.checkout,
            repos=found.repos,
            origin_repo_ids=tuple(repo.repo_id for repo in found.repos),
        )
        checkout = Path(found.checkout).resolve() if found.checkout else None
        errors = list(found.errors)
        # Nobody else looks after a repository outside of the checkout.
        covered = not errors and checkout is not None and checkout.is_dir()
        snapshots = WorkSnapshots(held.path, held.owner)
        for repo in found.repos:
            root = Path(repo.path).resolve()
            try:
                snapshots.refresh(root, checkout or root, label=held.turn.name)
            except Exception as exc:  # noqa: BLE001 - save the others all the same.
                errors.append(f"{root}: {exc}")
                covered = covered and checkout is not None and is_under(root, checkout)
        for repo_dir, manifest in snapshots.saved():
            self._attempt.add_saved(
                WipeSavedWork(
                    agent_name=held.turn.name,
                    artifacts_dir=str(held.path),
                    workspace_num=held.owner.workspace_num,
                    workspace_dir=str(checkout or repo_dir),
                    repo=repo_dir,
                    manifest=manifest,
                    partial=bool(errors),
                )
            )
        held.unsaved = None
        if not errors:
            return
        if held.must_save or not covered:
            self._retain(held, errors)
        held.unsaved = "; ".join(errors)

    @staticmethod
    def _retain(held: _HeldClaim, errors: list[str]) -> None:
        """Keep the claim for a person, and report the turn as stuck."""
        from sase.turns.stop_hold import current_claim
        from sase.turns.workspace_retention import settle_saved_workspace

        reason = (
            f"{held.workspace} holds unfinished work of {held.turn.name} that could "
            f"not be saved: {'; '.join(errors)}"
        )
        settled = settle_saved_workspace(held.owner, errors=errors)
        claim = current_claim(held.owner)
        if claim is None or not claim.pinned:
            reason += f" (and it could not be protected: {settled.reason})"
        raise ValueError(reason)

    def _release(self, held: _HeldClaim) -> None:
        from sase.core.workspace_retention import DISPOSITION_RELEASE
        from sase.running_field import release_workspace
        from sase.turns.stop_hold import current_claim
        from sase.turns.workspace_retention import settle_saved_workspace

        owner = held.owner
        if held.unsaved is None:
            settled = settle_saved_workspace(owner, errors=())
            released = (
                settled.disposition == DISPOSITION_RELEASE and settled.claim_changed
            )
            why = settled.reason
        else:
            result = release_workspace(
                owner.project_file,
                owner.workspace_num,
                owner.workflow,
                owner.cl_name,
                caller_tag="force-reuse-cleanup",
                expected_pid=owner.pid,
                artifacts_timestamp=owner.artifacts_timestamp,
            )
            released, why = result.success, result.error or "unknown error"
        if not released or current_claim(owner) is not None:
            raise ValueError(f"{held.workspace} could not be given back: {why}")
        self._attempt.released.append(held.turn.name)
        if held.unsaved is not None:
            self._attempt.warnings.append(
                f"the unfinished work of {held.turn.name} stays in {held.workspace}, "
                f"because it could not be saved: {held.unsaved}"
            )


def _owner_in_plan(
    project_file: str, claim: WorkspaceClaim, paths: dict[Path, Path]
) -> tuple[WorkspaceRetentionOwner, Path] | None:
    """Return *claim*'s owner and its directory in the plan, if it has one."""
    from sase.turns._workspace_retention.types import WorkspaceRetentionOwner
    from sase.turns.stop_hold import claim_owner

    owner = claim_owner(project_file, claim)
    if owner is not None:
        path = paths.get(Path(owner.artifacts_dir).resolve())
        return None if path is None else (owner, path)
    # The turn's directory is already gone, or it ran another workflow.
    named = [path for path in paths.values() if path.name == claim.artifacts_timestamp]
    if not named:
        return None
    if len(named) > 1:
        raise ValueError(
            f"several agents could own workspace #{claim.workspace_num}: "
            + ", ".join(map(str, named))
        )
    return (
        WorkspaceRetentionOwner(
            project_file=project_file,
            workspace_num=claim.workspace_num,
            workflow=claim.workflow,
            cl_name=claim.cl_name or "",
            artifacts_timestamp=claim.artifacts_timestamp or "",
            pid=claim.pid,
            artifacts_dir=str(named[0]),
        ),
        named[0],
    )


def _is_monitor_claim(claim: WorkspaceClaim) -> bool:
    from sase.monitor.claims import MONITOR_WORKSPACE_CLAIM_WORKFLOW

    return claim.workflow == MONITOR_WORKSPACE_CLAIM_WORKFLOW


def _has_done(path: Path) -> bool:
    return (path / "done.json").exists()


def _turn_without_metadata(
    project: str, path: Path, claim: WorkspaceClaim
) -> TurnFacts:
    """Describe a launch that claimed a workspace and died before it began."""
    from sase.agent.bead_stop.turn_facts import TurnFacts, TurnIdentity

    return TurnFacts(
        identity=TurnIdentity(
            artifacts_dir=str(path),
            project=project,
            timestamp=path.name,
            pid=claim.pid,
            process_identity=None,
            claim=(
                claim.workspace_num,
                claim.workflow,
                claim.cl_name or "",
                claim.pid,
                claim.artifacts_timestamp or "",
            ),
        ),
        name=path.name,
        state="ended",
        settled=True,
        alive=False,
        hijacked=False,
    )


__all__ = ["HeldWork"]
