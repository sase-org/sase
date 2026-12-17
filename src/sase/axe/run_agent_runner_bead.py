"""Post-preparation bead claims for the generic agent runner."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from sase.bead.model import Issue, Status

if TYPE_CHECKING:
    from sase.sdd.store import SddStore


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
    force_reuse_prior_owner: str | None = None,
    session_owner: str | None = None,
    strand_escalation_incident_id: str | None = None,
    submitted_at: str | None = None,
    run_id: str | None = None,
) -> Issue:
    """Claim *bead_id* after launch preparation and persist the mutation."""
    try:
        from sase.bead.force_reuse import (
            issue_is_in_progress_for_another_agent,
            issue_retains_force_reuse_owner,
            issue_retains_session_owner,
        )
        from sase.bead.store_locator import open_bead_project_for_beads_dir
        from sase.bead.sync import bead_store_write_lock

        # Heal a missing, torn, or stale beads sidecar before the claim
        # reads it. Recovery takes the same store git write lock and defers
        # on contention, so this must run outside `bead_store_write_lock`.
        store, beads_dir = _ready_launch_beads_store(
            workspace_dir,
            workspace_num,
        )

        def _claim_locked_span() -> tuple[Issue, bool, str]:
            # The mutation writes stream JSONL into a shared worktree, so it
            # and its commit hold one store-lock span: an integration that
            # rebased over the dirty mutation would discard the uncommitted
            # claim.
            with bead_store_write_lock(beads_dir) as already_locked:
                with open_bead_project_for_beads_dir(beads_dir) as project:
                    current_issue = project.show(bead_id)
                    if (
                        force_reuse_prior_owner is not None
                        and issue_retains_force_reuse_owner(
                            current_issue,
                            agent_name=agent_name,
                            prior_owner=force_reuse_prior_owner,
                        )
                    ):
                        claimed = current_issue
                        mutated = False
                        claim_assignee = agent_name
                    elif session_owner and issue_retains_session_owner(
                        current_issue, session_owner=session_owner
                    ):
                        claimed = current_issue
                        mutated = False
                        claim_assignee = session_owner
                    else:
                        claim_assignee = (
                            session_owner
                            if session_owner
                            and current_issue.status is not Status.CLOSED
                            else agent_name
                        )
                        if issue_is_in_progress_for_another_agent(
                            current_issue,
                            agent_name=claim_assignee,
                        ) and not _strand_escalation_may_take_over_bead(
                            incident_id=strand_escalation_incident_id,
                            bead_id=bead_id,
                            agent_name=claim_assignee,
                            current_assignee=current_issue.assignee,
                        ):
                            raise RuntimeError(
                                f"bead '{bead_id}' is already in_progress and "
                                f"assigned to '{current_issue.assignee}'"
                            )
                        claimed = project.claim_for_agent_launch(
                            bead_id,
                            claim_assignee,
                            submitted_at=submitted_at,
                            run_id=run_id,
                        )
                        mutated = project.mutation_changed

                # In-tree bead mutations remain ordinary workspace edits that
                # the agent will commit with its implementation. Every managed
                # standalone SDD repository must durably record and
                # synchronously publish the claim before model execution.
                if mutated and not store.is_in_tree:
                    from sase.sdd.files import commit_sdd_store_files

                    committed = commit_sdd_store_files(
                        store,
                        (
                            f"chore(beads): note closed-bead launch of {bead_id} "
                            f"for {claim_assignee}"
                            if claimed.status is Status.CLOSED
                            else f"chore(beads): claim {bead_id} for {claim_assignee}"
                        ),
                        auto_commit_type="beads",
                        paths=[beads_dir],
                        push_after_commit=False,
                        artifacts_dir=Path(artifacts_dir),
                        already_locked=already_locked,
                    )
                    if not committed:
                        raise RuntimeError(
                            f"bead store mutation for {bead_id} produced no "
                            "local SDD commit"
                        )
            return claimed, mutated, claim_assignee

        try:
            issue, changed, claim_assignee = _claim_locked_span()
        except KeyError as exc:
            if not _is_missing_issue_error(exc):
                raise
            store, beads_dir = _ready_launch_beads_store(
                workspace_dir,
                workspace_num,
                fresh=True,
            )
            issue, changed, claim_assignee = _claim_locked_span()

        if changed and not store.is_in_tree:
            from sase.bead.sync import publish_bead_claim

            publish_bead_claim(beads_dir, bead_id, claim_assignee)
            _schedule_launch_claim_convergence(workspace_dir)
        return issue
    except Exception as exc:
        raise RuntimeError(
            f"Failed to claim bead '{bead_id}' for agent '{agent_name}': {exc}"
        ) from exc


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
        from sase.agent.strand_escalation_launch import planned_strand_successor_name
        from sase.bead.force_reuse import same_current_owner_agent_name
        from sase.plan_chain import agent_session_base

        incident = incident_by_id(incident_id)
        if not isinstance(incident, Mapping):
            return False
        payload = incident.get("payload")
        if (
            incident.get("trigger") != "strand"
            or incident.get("state") not in {"reserved", "launched"}
            or not isinstance(payload, dict)
            or payload.get("bead_id") != bead_id
        ):
            return False
        expected_successor = incident.get("successor") or planned_strand_successor_name(
            incident
        )
        if not isinstance(expected_successor, str) or not same_current_owner_agent_name(
            agent_name, expected_successor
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
