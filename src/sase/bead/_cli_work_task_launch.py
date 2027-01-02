"""Claim, publish and start one task bead whose agents are cleaned up."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sase.bead._cli_work_task_types import (
    TaskBeadWorkError,
    TaskWorkResult,
    not_started,
)
from sase.bead._store_contention import (
    BeadStoreContentionError,
    retry_bead_store_mutation,
)
from sase.bead.changes.origin import bead_event_origin
from sase.bead.cli_crud_common import issue_output_title
from sase.bead.cli_work_cleanup import (
    ForcedReuseCleanupError,
    rollback_task_work_launch,
)
from sase.bead.cli_work_commit import (
    TaskLaunchCheckpointError,
    checkpoint_task_work_launch,
)
from sase.bead.cli_work_launch import launch_bead_work_agents
from sase.bead.cli_work_name_preflight import (
    explain_bead_work_launch_name_collision,
    preflight_bead_work_launch_names,
)
from sase.bead.model import Status

if TYPE_CHECKING:
    from sase.agent.launch_timing import LaunchTimingRecorder
    from sase.agent.launch_types import AgentLaunchResult
    from sase.bead._cli_work_task_prompt import TaskPrompt
    from sase.bead.changes.session import LaunchBeadBaseline
    from sase.bead.cli_work_cleanup_types import BeadWorkLaunchSelection
    from sase.bead.cli_work_saved_note import SavedWorkNotes
    from sase.bead.model import Issue
    from sase.bead.project import BeadProject
    from sase.core.bead_changes_facade import BeadSessionRole


_CHECKPOINT_FAILED = "could not publish the launch checkpoint"
_RENUMBERED = "the bead was renumbered during the launch"


@dataclass(frozen=True)
class _TaskClaim:
    """A task that the launch claims, and what to restore if it fails."""

    proj: BeadProject
    task_id: str
    prompt: TaskPrompt
    before: Issue
    prior_status: Status
    prior_assignee: str
    no_push: bool

    def roll_back(
        self,
        *,
        task_id: str | None = None,
        launched_results: list[AgentLaunchResult] | None = None,
    ) -> None:
        """Undo the claim. *task_id* names the bead if it was renumbered."""
        rollback_task_work_launch(
            self.proj,
            self.task_id if task_id is None else task_id,
            prior_status=self.prior_status,
            prior_assignee=self.prior_assignee,
            no_push=self.no_push,
            launched_results=launched_results,
        )


def launch_selected_task(
    proj: BeadProject,
    issue: Issue,
    prompt: TaskPrompt,
    selection: BeadWorkLaunchSelection,
    launch_query: str,
    *,
    task_id: str,
    claim_assignee: str,
    notes: SavedWorkNotes,
    no_push: bool,
    close_events: dict[str, str],
    launch_baseline: LaunchBeadBaseline | None,
    timer: LaunchTimingRecorder,
) -> TaskWorkResult:
    """Claim the task, publish the claim, and start the agents of *selection*."""
    from sase.bead.changes.session import seed_launch_baselines

    research_plan = prompt.research_plan
    try:
        preflight_bead_work_launch_names(
            selection.launch_names,
            resume_command=prompt.resume_command(task_id),
            timer=timer,
        )
    except ForcedReuseCleanupError as exc:
        raise TaskBeadWorkError(
            str(exc), refusal=not_started("the agent name is not free")
        ) from exc

    claim = _TaskClaim(
        proj,
        task_id,
        prompt,
        issue,
        prior_status=issue.status,
        prior_assignee=issue.assignee,
        no_push=no_push,
    )
    claim_assignee = selection.swarm_retries.get(claim_assignee, claim_assignee)
    _preclaim(claim, claim_assignee, timer=timer)

    # From here on every commit of the launch includes the notes.
    notes.add_to_launch()

    _publish_claim(claim, timer=timer)

    launched_names = (
        tuple(
            name
            for name in research_plan.segment_names
            if name in selection.launch_names
        )
        if research_plan is not None
        else (task_id,)
    )
    segment_extra_env = _segment_env(
        issue, prompt, selection, task_id=task_id, close_events=close_events
    )
    results = _start_agents(
        claim,
        prompt,
        selection,
        launch_query,
        segment_extra_env=segment_extra_env,
        timer=timer,
    )

    seed_launch_baselines(
        launch_baseline,
        _launched_readers(task_id, launched_names, segment_extra_env),
    )

    lead_result = next(
        (
            result
            for result in results
            if getattr(result, "agent_name", None) == claim_assignee
        ),
        results[-1],
    )
    workspace_num = lead_result.workspace_num
    display_title = issue_output_title(issue)
    if research_plan is not None:
        kind = "research swarm" if research_plan.declared else "swarm"
        print(
            f"✓ Launched {kind} {claim_assignee} "
            f"({len(results)} agent(s)) for task {task_id} — {display_title} "
            f"(workspace {workspace_num})"
        )
    else:
        print(
            f"✓ Launched agent {task_id} for task {task_id} — {display_title} "
            f"(workspace {workspace_num})"
        )
    return TaskWorkResult(
        task_id=task_id,
        agent_name=claim_assignee,
        launch_state="launched",
        workspace_num=workspace_num,
    )


def _preclaim(
    claim: _TaskClaim, claim_assignee: str, *, timer: LaunchTimingRecorder
) -> None:
    """Assign the task to *claim_assignee* before anything is published."""
    proj, task_id = claim.proj, claim.task_id
    try:
        # A contended preclaim never reaches the store, so an exhausted retry
        # budget leaves the task exactly as it was found — nothing to roll back.
        with timer.stage("preclaim"), bead_event_origin("host"):
            retry_bead_store_mutation(
                lambda: proj.update(
                    task_id,
                    status=Status.IN_PROGRESS.value,
                    assignee=claim_assignee,
                ),
                beads_dir=proj.beads_dir,
                what=f"preclaim task {task_id}",
                resume_command=claim.prompt.resume_command(task_id),
            )
    except (BeadStoreContentionError, KeyError, ValueError) as exc:
        raise TaskBeadWorkError(
            str(exc), refusal=not_started("could not claim the bead")
        ) from exc


def _publish_claim(claim: _TaskClaim, *, timer: LaunchTimingRecorder) -> None:
    """Publish the launch checkpoint, or roll the claim back and raise."""
    task_id = claim.task_id
    task_relocations: tuple[Any, ...] = ()
    try:
        with timer.stage("graph_publication"):
            checkpoint_result = checkpoint_task_work_launch(
                claim.proj.beads_dir,
                task_id,
                no_push=claim.no_push,
                timer=timer,
            )
            task_relocations = tuple(getattr(checkpoint_result, "bead_relocations", ()))
    except TaskLaunchCheckpointError as exc:
        claim.roll_back()
        raise TaskBeadWorkError(
            str(exc), refusal=not_started(_CHECKPOINT_FAILED)
        ) from exc
    except Exception as exc:
        claim.roll_back()
        raise TaskBeadWorkError(
            f"task launch checkpoint failed before agent launch for {task_id}: {exc}",
            refusal=not_started(_CHECKPOINT_FAILED),
        ) from exc

    if task_relocations:
        _stop_if_renumbered(claim, task_relocations)


def _stop_if_renumbered(claim: _TaskClaim, task_relocations: tuple[Any, ...]) -> None:
    """Roll back and raise if the publication gave the task another ID."""
    from sase.bead.relocation import (
        relocations_for_subtree,
        resolve_own_bead_id,
    )

    proj, task_id, issue = claim.proj, claim.task_id, claim.before
    own_relocations = relocations_for_subtree(task_id, task_relocations)
    try:
        moved_task_id = resolve_own_bead_id(proj.show, issue, own_relocations)
    except ValueError as exc:
        if _pre_publication_task_still_matches(proj, issue, task_id):
            claim.roll_back()
        raise TaskBeadWorkError(
            f"task launch publication relocated {task_id} but the moved "
            f"task could not be located: {exc}. "
            "For broader diagnostics, run `sase doctor -v`.",
            refusal=not_started(_RENUMBERED),
        ) from exc
    if moved_task_id != task_id:
        claim.roll_back(task_id=moved_task_id)
        raise TaskBeadWorkError(
            f"task {task_id} was renumbered to {moved_task_id} "
            "during publication; "
            f"resume with: {claim.prompt.resume_command(moved_task_id)}",
            refusal=not_started(_RENUMBERED),
        )


def _pre_publication_task_still_matches(proj: Any, before: Any, task_id: str) -> bool:
    """Return whether ``task_id`` still holds ``before``'s creation identity."""

    try:
        current = proj.show(task_id)
    except (KeyError, ValueError):
        return False
    return (
        getattr(current, "issue_type", None) == getattr(before, "issue_type", None)
        and getattr(current, "title", None) == getattr(before, "title", None)
        and getattr(current, "created_at", None) == getattr(before, "created_at", None)
        and getattr(current, "created_by", None) == getattr(before, "created_by", None)
    )


def _segment_env(
    issue: Issue,
    prompt: TaskPrompt,
    selection: BeadWorkLaunchSelection,
    *,
    task_id: str,
    close_events: dict[str, str],
) -> tuple[dict[str, str], ...]:
    """Return the extra environment of each agent that the launch starts."""
    from sase.bead.work import (
        research_task_work_segment_env,
        task_work_segment_env,
    )

    research_plan = prompt.research_plan
    if research_plan is None:
        return task_work_segment_env(
            task_id,
            size=issue.size,
            is_planner=prompt.is_planner,
            close_events=close_events,
        )
    return research_task_work_segment_env(
        task_id,
        research_plan.segment_names,
        lead_name=research_plan.lead_name,
        declared=research_plan.declared,
        launch_names=selection.launch_names,
        close_events=close_events,
        extra_env=research_plan.tribe_handoff_env(
            selection.launch_names, joins_clan=selection.joins_clan
        ),
    )


def _start_agents(
    claim: _TaskClaim,
    prompt: TaskPrompt,
    selection: BeadWorkLaunchSelection,
    launch_query: str,
    *,
    segment_extra_env: tuple[dict[str, str], ...],
    timer: LaunchTimingRecorder,
) -> list[AgentLaunchResult]:
    """Start every expected agent, or roll the claim back and raise.

    The errors carry no refusal, because some of the agents may be running.
    """
    task_id = claim.task_id
    expected_names = (
        set(selection.launch_names) if prompt.research_plan is not None else {task_id}
    )
    expected_count = len(expected_names)

    try:
        with timer.stage("agent_launch"):
            results = launch_bead_work_agents(
                launch_query,
                segment_extra_env=segment_extra_env,
                expected_names=expected_names,
                launch_context=prompt.vcs_context,
            )
    except Exception as exc:
        claim.roll_back(launched_results=list(getattr(exc, "results", [])))
        collision_detail = explain_bead_work_launch_name_collision(
            exc,
            selection.launch_names,
            resume_command=prompt.resume_command(task_id),
            timer=timer,
        )
        detail = collision_detail if collision_detail is not None else str(exc)
        raise TaskBeadWorkError(
            f"agent launch failed for task {task_id}: {detail}\n"
            "For broader diagnostics, run `sase doctor -v`."
        ) from exc

    if len(results) != expected_count:
        claim.roll_back(launched_results=results)
        raise TaskBeadWorkError(
            f"agent launch failed for task {task_id}: expected {expected_count} "
            f"task agent(s), but launcher returned {len(results)} results"
        )
    return results


def _launched_readers(
    task_id: str,
    launched_names: Sequence[str],
    segment_extra_env: Sequence[Mapping[str, str]],
) -> dict[str, BeadSessionRole]:
    """Return the launched agents that own or follow *task_id*, by name."""
    from sase.agent.launch_bead import launch_bead_fields_from_env
    from sase.assigned_bead import FOLLOWS_FIELD, SASE_BEAD_ID_ENV

    readers: dict[str, BeadSessionRole] = {}
    for name, env in zip(launched_names, segment_extra_env, strict=True):
        if env.get(SASE_BEAD_ID_ENV) == task_id:
            readers[name] = "owner"
        elif task_id in launch_bead_fields_from_env(env).get(FOLLOWS_FIELD, ()):
            readers[name] = "follower"
    return readers


__all__ = ["launch_selected_task"]
