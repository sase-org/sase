"""Post-preparation bead claims for the generic agent runner."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from sase.agent.bead_takeover import (
    BeadTakeoverPermission,
    BeadTakeoverRefusedError,
    refusal,
)
from sase.agent.start_refusal import StartRefusedError
from sase.bead.model import Issue, Status
from sase.bead.takeover import (
    BeadClaimer,
    BeadTakeoverCheck,
    bead_holder,
    check_bead_takeover,
    held_by_another_agent,
)
from sase.bead.takeover_messages import takeover_note
from sase.bead.takeover_unpublished import (
    forget_takeover,
    remember_takeover,
    with_unpublished_takeover,
)

if TYPE_CHECKING:
    from sase.axe.run_agent_runner_strand import StrandRecovery
    from sase.bead.project import BeadProject
    from sase.sdd.store import SddStore

#: How long a claim waits for another claim or a cancel of the same bead.
_BEAD_LOCK_SECONDS = 60.0

#: The core's code for a bead that was closed after the launch was submitted.
_CLOSED_WHILE_QUEUED = "closed_while_queued:"

_logger = logging.getLogger(__name__)


def _is_missing_issue_error(exc: BaseException) -> bool:
    return isinstance(exc, KeyError) and "Issue not found:" in str(exc)


def _ready_launch_beads_store(
    workspace_dir: str,
    workspace_num: int,
    *,
    fresh: bool = False,
) -> tuple[SddStore, Path]:
    from sase.sdd.store import ensure_sdd_kind_clone, resolve_sdd_store

    ensure_sdd_kind_clone(
        workspace_dir,
        workspace_num,
        "beads",
        strict=True,
        fresh=fresh,
    )
    store = resolve_sdd_store(workspace_dir, workspace_num)
    beads_dir = store.kind_root("beads")
    if not beads_dir.is_dir():
        raise RuntimeError(
            "beads store could not be materialized for workspace "
            f"#{workspace_num} at {beads_dir}"
        )
    return store, beads_dir


def claim_bead_for_agent_launch(
    *,
    agent_name: str,
    bead_id: str,
    workspace_dir: str,
    workspace_num: int,
    artifacts_dir: str,
    project_name: str | None = None,
    force_reuse_prior_owner: str | None = None,
    session_owner: str | None = None,
    strand_escalation_incident_id: str | None = None,
    recovery: StrandRecovery | None = None,
    takeover: BeadTakeoverPermission | None = None,
    on_takeover: Callable[[BeadTakeoverCheck], None] | None = None,
    submitted_at: str | None = None,
    run_id: str | None = None,
) -> Issue:
    """Claim *bead_id* after launch preparation and persist the mutation.

    With *project_name* the claim is alone with the bead on this machine until
    it is published, and it reads the newest store. Another agent's bead is only
    taken over with *takeover*, and only if the rule still allows it;
    *on_takeover* then hears about it. Raises
    :class:`~sase.agent.bead_takeover.BeadTakeoverRefusedError` if it does not.

    *recovery* says that this is an automatic recovery of the bead. A bead that
    was closed since then raises
    :class:`~sase.axe.run_agent_runner_strand.StrandRecoveryNotNeededError`.
    """
    project = None if project_name == "home" else project_name or None
    try:
        # Heal a missing, torn, or stale beads sidecar before the claim
        # reads it. Recovery takes the same store git write lock and defers
        # on contention, so this must run outside `bead_store_write_lock`.
        store, beads_dir = _ready_launch_beads_store(workspace_dir, workspace_num)
        with _alone_with_bead(project, bead_id, beads_dir, required=bool(takeover)):
            if project is not None:
                try:
                    store, beads_dir = _ready_launch_beads_store(
                        workspace_dir, workspace_num, fresh=True
                    )
                except Exception:
                    if takeover is not None:
                        raise
                    # An ordinary claim makes do with the store it has.
                    _logger.warning(
                        "Could not refresh the bead store before claiming %s",
                        bead_id,
                        exc_info=True,
                    )
            claim = _BeadClaim(
                agent_name=agent_name,
                bead_id=bead_id,
                artifacts_dir=artifacts_dir,
                project=project,
                force_reuse_prior_owner=force_reuse_prior_owner,
                session_owner=session_owner,
                strand_escalation_incident_id=strand_escalation_incident_id,
                recovery=recovery,
                takeover=takeover,
                submitted_at=submitted_at,
                run_id=run_id,
            )
            try:
                claimed = claim.write(store, beads_dir)
            except KeyError as exc:
                if not _is_missing_issue_error(exc):
                    raise
                store, beads_dir = _ready_launch_beads_store(
                    workspace_dir,
                    workspace_num,
                    fresh=True,
                )
                claimed = claim.write(store, beads_dir)

            if claimed.changed and not store.is_in_tree:
                from sase.bead.sync import publish_bead_claim

                outcome = publish_bead_claim(beads_dir, bead_id, claimed.assignee)
                if claimed.taken_over is not None and project and outcome.pushed:
                    forget_takeover(project, claimed.issue.id)
                _schedule_launch_claim_convergence(workspace_dir)
        if claimed.taken_over is not None and on_takeover is not None:
            on_takeover(claimed.taken_over)
        return claimed.issue
    except StartRefusedError:
        raise
    except Exception as exc:
        raise RuntimeError(
            f"Failed to claim bead '{bead_id}' for agent '{agent_name}': {exc}"
        ) from exc


@contextmanager
def _alone_with_bead(
    project: str | None, bead_id: str, beads_dir: Path, *, required: bool
) -> Iterator[None]:
    """Keep every other claim, and a cancel, away from the bead meanwhile."""
    if project is None:
        yield
        return
    from sase.agent.bead_stop.locks import lock_beads
    from sase.agent.bead_stop.scope import BeadScopeError, load_bead_scope

    try:
        scope = load_bead_scope(project, [bead_id], beads_dir, descend=False)
    except BeadScopeError:
        if required:
            raise
        yield
        return
    locks = lock_beads(scope, scope.beads, timeout=_BEAD_LOCK_SECONDS)
    if locks is None and required:
        raise BeadTakeoverRefusedError(
            f"Nothing was started for bead {bead_id}: another launch or a cancel "
            "is busy with it.\nTry again in a minute."
        )
    try:
        yield
    finally:
        if locks is not None:
            locks.release()


@dataclass(frozen=True, slots=True)
class _Claimed:
    """What a claim did to the bead."""

    issue: Issue
    changed: bool
    assignee: str
    taken_over: BeadTakeoverCheck | None = None


@dataclass(frozen=True, slots=True)
class _BeadClaim:
    """One agent's claim, ready to be written to a store."""

    agent_name: str
    bead_id: str
    artifacts_dir: str
    project: str | None
    force_reuse_prior_owner: str | None
    session_owner: str | None
    strand_escalation_incident_id: str | None
    recovery: StrandRecovery | None
    takeover: BeadTakeoverPermission | None
    submitted_at: str | None
    run_id: str | None

    def write(self, store: SddStore, beads_dir: Path) -> _Claimed:
        """Claim the bead in *store* and commit the claim."""
        from sase.bead.store_locator import open_bead_project_for_beads_dir
        from sase.bead.sync import bead_store_write_lock

        # The mutation writes stream JSONL into a shared worktree, so it
        # and its commit hold one store-lock span: an integration that
        # rebased over the dirty mutation would discard the uncommitted
        # claim.
        with bead_store_write_lock(beads_dir) as already_locked:
            with open_bead_project_for_beads_dir(beads_dir) as project:
                claimed = self._mutate(project, beads_dir)

            # In-tree bead mutations remain ordinary workspace edits that
            # the agent will commit with its implementation. Every managed
            # standalone SDD repository must durably record and
            # synchronously publish the claim before model execution.
            if claimed.changed and not store.is_in_tree:
                from sase.sdd.files import commit_sdd_store_files

                committed = commit_sdd_store_files(
                    store,
                    self._commit_message(claimed),
                    auto_commit_type="beads",
                    paths=[beads_dir],
                    push_after_commit=False,
                    artifacts_dir=Path(self.artifacts_dir),
                    already_locked=already_locked,
                )
                if not committed:
                    raise RuntimeError(
                        f"bead store mutation for {self.bead_id} produced no "
                        "local SDD commit"
                    )
        return claimed

    def _mutate(self, project: BeadProject, beads_dir: Path) -> _Claimed:
        from sase.bead.force_reuse import (
            issue_retains_force_reuse_owner,
            issue_retains_session_owner,
        )

        stored = project.show(self.bead_id)
        # Before anything is written: a close from before the launch would
        # otherwise attach to the bead and leave a note on it.
        self._refuse_closed_recovery(stored, beads_dir)
        current = (
            stored
            if self.project is None
            else with_unpublished_takeover(self.project, stored)
        )
        if self.force_reuse_prior_owner is not None and issue_retains_force_reuse_owner(
            current,
            agent_name=self.agent_name,
            prior_owner=self.force_reuse_prior_owner,
        ):
            return _Claimed(current, False, self.agent_name)
        if self.session_owner and issue_retains_session_owner(
            current, session_owner=self.session_owner
        ):
            return _Claimed(current, False, self.session_owner)

        assignee = (
            self.session_owner
            if self.session_owner and current.status is not Status.CLOSED
            else self.agent_name
        )
        taken_over = self._settle_ownership(current, assignee, beads_dir)
        try:
            issue = project.claim_for_agent_launch(
                self.bead_id,
                assignee,
                submitted_at=self.submitted_at,
                run_id=self.run_id,
            )
        except ValueError as exc:
            if _CLOSED_WHILE_QUEUED in str(exc):
                self._refuse_closed_recovery(project.show(self.bead_id), beads_dir)
            raise
        changed = project.mutation_changed
        if taken_over is not None and self.project is not None:
            issue = project.append_note(
                issue.id,
                takeover_note(taken_over, assignee),
                author=self.agent_name,
            )
            # Written before the claim is published, because a runner that dies
            # in between must not leave the bead looking like the old agent's.
            remember_takeover(
                self.project,
                issue.id,
                earlier_owner=stored.assignee,
                assignee=assignee,
            )
        return _Claimed(issue, changed, assignee, taken_over)

    def _refuse_closed_recovery(self, issue: Issue, beads_dir: Path) -> None:
        """Raise when this recovers a bead that was closed in the meantime."""
        if self.recovery is None:
            return
        from sase.axe.run_agent_runner_strand import StrandRecoveryNotNeededError

        reason = self.recovery.closed_reason(issue)
        if reason is not None:
            raise StrandRecoveryNotNeededError(reason, beads_dir)

    def _settle_ownership(
        self, current: Issue, assignee: str, beads_dir: Path
    ) -> BeadTakeoverCheck | None:
        """Return the takeover that this claim is, or ``None`` for an ordinary one.

        Raises when the bead is another agent's and stays that way.
        """
        from sase.bead.force_reuse import issue_is_in_progress_for_another_agent

        in_progress_elsewhere = issue_is_in_progress_for_another_agent(
            current, agent_name=assignee
        )
        if in_progress_elsewhere and _strand_escalation_may_take_over_bead(
            incident_id=self.strand_escalation_incident_id,
            bead_id=self.bead_id,
            agent_name=assignee,
            current_assignee=current.assignee,
        ):
            return None
        if in_progress_elsewhere and (self.takeover is None or self.project is None):
            raise RuntimeError(
                f"bead '{self.bead_id}' is already in_progress and "
                f"assigned to '{current.assignee}'"
            )
        if self.project is None or not self._needs_the_rule(current, assignee):
            return None
        check = check_bead_takeover(
            self.project,
            current,
            BeadClaimer(assignee, self.session_owner),
            beads_dir=beads_dir,
            own_launch_proc_id=(
                None if self.takeover is None else self.takeover.launch_proc_id
            ),
        )
        if check.refused:
            raise refusal(check, self.project)
        if not check.allowed:
            return None
        expected = None if self.takeover is None else self.takeover.assignee
        if expected and expected != bead_holder(check.issue):
            raise BeadTakeoverRefusedError(
                f"Nothing was started for bead {current.id}: it went from "
                f"{expected} to {bead_holder(check.issue)} while this launch was "
                "on its way."
            )
        return check

    def _needs_the_rule(self, current: Issue, assignee: str) -> bool:
        claimer = BeadClaimer(assignee, self.session_owner)
        if self.takeover is None:
            # What a waiting agent reserved goes to the first that starts, but an
            # agent's unfinished close keeps its bead from everybody else.
            return current.completion_failure is not None and held_by_another_agent(
                current, claimer
            )
        if current.status is Status.CLOSED:
            return not claimer.is_agent(current.assignee)
        return held_by_another_agent(current, claimer)

    def _commit_message(self, claimed: _Claimed) -> str:
        if claimed.issue.status is Status.CLOSED:
            return (
                f"chore(beads): note closed-bead launch of {self.bead_id} "
                f"for {claimed.assignee}"
            )
        return f"chore(beads): claim {self.bead_id} for {claimed.assignee}"


def _strand_escalation_may_take_over_bead(
    *,
    incident_id: str | None,
    bead_id: str,
    agent_name: str,
    current_assignee: str | None,
) -> bool:
    """Allow only the recorded live strand successor to take its stranded bead."""
    if not incident_id or not current_assignee:
        return False
    try:
        from sase.agent.escalation_ledger import incident_by_id
        from sase.agent.strand_escalation_launch import is_planned_strand_successor
        from sase.bead.force_reuse import same_current_owner_agent_name
        from sase.plan_chain import agent_session_base

        incident = incident_by_id(incident_id)
        if not isinstance(incident, Mapping):
            return False
        payload = incident.get("payload")
        if (
            incident.get("state") not in {"reserved", "launched"}
            or not isinstance(payload, dict)
            or not is_planned_strand_successor(
                incident, agent_name=agent_name, bead_id=bead_id
            )
        ):
            return False
        stranded_assignee = payload.get("stranded_assignee")
        if not isinstance(stranded_assignee, str) or not stranded_assignee.strip():
            predecessor = incident.get("predecessor")
            if not isinstance(predecessor, str) or not predecessor.strip():
                return False
            stranded_assignee = agent_session_base(predecessor) or predecessor
        return same_current_owner_agent_name(current_assignee, stranded_assignee)
    except Exception:  # noqa: BLE001 - takeover authorization fails closed.
        return False


def closed_bead_launch_notice(issue: Issue) -> str:
    """Explain the runner's closed-bead attachment before the agent prompt."""
    resolution = issue.resolution.value if issue.resolution is not None else "unknown"
    closed_at = issue.closed_at or "unknown"
    return (
        f"Host notice: bead `{issue.id}` was already closed ({resolution}, "
        f"{closed_at}) when this run started. This run is attached to it without "
        "reopening it, and a `CLOSED-BEAD LAUNCH:` note on the bead records the "
        "relaunch. First check whether the earlier work already landed "
        f"(`git log --grep {issue.id}` and the bead's notes via `sase bead read "
        f"{issue.id}`). If it did, verify it and finish without redoing it; closing "
        f"the bead again is a safe no-op. If the work is genuinely unfinished, run "
        f"`sase bead open {issue.id}` first and close it yourself with `sase bead "
        f'close {issue.id} --note "<what you verified>"` when done (the finalizer '
        "will not close a reopened `open` bead). If the resolution is `canceled` or "
        "`superseded`, do not redo the work unless this prompt explicitly asks for it."
    )


def _schedule_launch_claim_convergence(workspace_dir: str) -> None:
    """Hint primary-sidecar sync after a published launch claim."""

    from sase.bead.background_store import schedule_beads_sidecar_convergence
    from sase.workspace_provider.marker import find_marker_from_cwd

    try:
        found = find_marker_from_cwd(workspace_dir)
    except Exception:
        return
    if found is None:
        return
    _checkout, marker = found
    project = marker.project_key or marker.project_name
    if project:
        schedule_beads_sidecar_convergence(project)


__all__ = ["claim_bead_for_agent_launch", "closed_bead_launch_notice"]
