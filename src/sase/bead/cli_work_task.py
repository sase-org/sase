"""Standalone task-bead orchestration for ``sase bead work``.

This module checks the task, reviews the agents that the launch replaces, and
cleans them up. ``_cli_work_task_prompt`` renders the prompt and
``_cli_work_task_launch`` claims the task and starts its agents. Patch the module
that uses a helper, not this one, unless it uses the helper itself.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

from sase.bead.standing import is_run_request
from sase.bead._cli_work_task_launch import launch_selected_task
from sase.bead._cli_work_task_prompt import (
    TaskPrompt,
    render_task_recipe,
    resolve_task_recipe,
)
from sase.bead._cli_work_task_types import (
    TaskBeadWorkError,
    TaskLaunchState,
    TaskWorkResult,
    not_started,
)
from sase.bead.contributions import save_missing_before_launch
from sase.bead.cli_work_cleanup import (
    ForcedReuseCleanupError,
    prepare_selected_bead_work_force_reuse,
    preview_bead_work_launch_selection,
    revalidate_bead_work_launch_selection,
)
from sase.bead.cli_work_cleanup_loop import (
    CleanupDeclinedError,
    CleanupRun,
    CleanupSteps,
    clean_up_for_launch,
)
from sase.bead.cli_work_cleanup_types import (
    CleanupPreview,
    format_blocked_cleanup_error,
)
from sase.bead.cli_crud_common import issue_output_title
from sase.bead.cli_work_plan import (
    confirm_cleanup,
    confirm_launch,
    nothing_to_launch_message,
    print_planned_task_swarm,
    print_task_swarm_work_summary,
    print_task_work_summary,
    render_blocked_launch_warning,
    render_task_cleanup_preview,
)
from sase.bead.cli_work_saved_note import SavedWorkNotes
from sase.bead.cli_work_tale_hint import print_approved_tale_hint
from sase.bead.cli_work_task_eligibility import require_launchable_task
from sase.bead.cli_work_task_slots import (
    former_owner_still_running,
    live_former_delivery,
    research_task_work_slots,
    running_elsewhere_reason,
    task_launch,
    task_work_slots,
)
from sase.bead.launch_refusal import LaunchRefusal
from sase.bead.work_queue_flags import urgency_summaries
from sase.bead.model import IssueType

if TYPE_CHECKING:
    from sase.agent.launch_timing import LaunchTimingRecorder
    from sase.bead.changes.session import LaunchBeadBaseline
    from sase.bead.cli_work_cleanup_types import BeadWorkLaunchSelection
    from sase.bead.model import Issue
    from sase.bead.operation_context import BeadOperationContext
    from sase.bead.project import BeadProject
    from sase.bead.task_swarm_types import TaskSwarmPlan


def _active_task_agent_name(
    claim_assignee: str,
    selection: BeadWorkLaunchSelection,
    *,
    assignee: str,
    is_research: bool,
) -> str:
    if selection.running_elsewhere:
        return assignee or selection.running_elsewhere[0].name
    preserved_names = selection.preserved_names
    if is_research:
        return selection.swarm_retries.get(claim_assignee, claim_assignee)
    return preserved_names[0] if preserved_names else claim_assignee


def _already_running_result(
    task_id: str,
    claim_assignee: str,
    selection: BeadWorkLaunchSelection,
    *,
    assignee: str,
    is_research: bool,
) -> TaskWorkResult:
    """Report a launch that had nothing to start, and say why."""
    agent_name = _active_task_agent_name(
        claim_assignee, selection, assignee=assignee, is_research=is_research
    )
    print(
        nothing_to_launch_message(
            f"Task {task_id}",
            selection,
            otherwise=(
                running_elsewhere_reason(selection)
                if selection.running_elsewhere
                else f"is already assigned to live agent {agent_name}"
            ),
        )
    )
    return TaskWorkResult(
        task_id=task_id, agent_name=agent_name, launch_state="already_running"
    )


def _preview_task_swarm(issue: Any, swarm: TaskSwarmPlan) -> TaskWorkResult:
    """Show who a swarm block would start, or fail with what to write instead."""
    print_planned_task_swarm(issue.id, issue_output_title(issue), swarm)
    if swarm.refusal is not None:
        raise TaskBeadWorkError(
            swarm.refusal.message,
            refusal=LaunchRefusal("recipe", swarm.refusal.message),
        )
    return TaskWorkResult(
        task_id=issue.id,
        agent_name=swarm.owner or issue.id,
        launch_state="dry_run",
    )


def _print_work_summary(issue: Issue, prompt: TaskPrompt, *, task_id: str) -> None:
    """Say which worker or swarm the task launches."""
    display_title = issue_output_title(issue)
    if prompt.swarm is not None:
        print_planned_task_swarm(task_id, display_title, prompt.swarm)
    elif prompt.research_plan is not None:
        print_task_swarm_work_summary(
            task_id,
            display_title,
            clan=prompt.research_plan.clan,
            agent_names=prompt.research_plan.segment_names,
        )
    else:
        print_task_work_summary(task_id, display_title, model=prompt.model)


def _print_urgency(urgency: int | None) -> None:
    from sase.bead.work_queue_capacity import read_machine_limit

    if urgency is not None:
        for line in urgency_summaries(urgency, read_machine_limit()):
            print(line)


def launch_task_bead_work(
    proj: BeadProject,
    task_id: str,
    *,
    dry_run: bool,
    yes: bool,
    no_push: bool,
    yes_to_all: bool = False,
    feedback: str | None = None,
    urgency: int | None = None,
    timer: LaunchTimingRecorder | None = None,
    bead_context: BeadOperationContext | None = None,
) -> TaskWorkResult:
    """Validate, checkpoint, and launch a task's worker or swarm.

    *urgency* is the level of every agent, in place of any that the recipe names.
    """
    if timer is None:
        from sase.agent.launch_timing import LaunchTimingRecorder

        owned_timer = LaunchTimingRecorder(
            "bead_work",
            {"bead_id": task_id, "dry_run": dry_run},
            info_env_vars=("SASE_BEAD_WORK_TIMING",),
            durable=True,
        )
        with owned_timer:
            return launch_task_bead_work(
                proj,
                task_id,
                dry_run=dry_run,
                yes=yes,
                no_push=no_push,
                yes_to_all=yes_to_all,
                feedback=feedback,
                urgency=urgency,
                timer=owned_timer,
                bead_context=bead_context,
            )

    from sase.bead.changes.session import read_launch_baseline

    # Read event IDs before reading the bead text that goes into the prompt:
    # an edit in between then costs one extra read instead of being lost.
    launch_baseline: LaunchBeadBaseline | None = (
        None if dry_run else read_launch_baseline(proj.beads_dir, task_id)
    )
    issue = proj.show(task_id)
    if issue.issue_type is not IssueType.TASK:
        raise TaskBeadWorkError(
            f"sase bead work task launches require a task bead "
            f"(got {issue.issue_type.value} for {task_id})",
            refusal=not_started("the bead is not a task"),
        )
    if is_run_request(issue):
        if urgency is not None:
            raise TaskBeadWorkError(
                f"--urgency does not apply to {task_id}: a standing task runs its "
                "job's own recipe",
                refusal=not_started("the run takes no urgency level"),
            )
        from sase.bead.cli_work_run import launch_requested_run

        return launch_requested_run(issue, dry_run=dry_run, yes=yes or yes_to_all)
    close_events = require_launchable_task(issue, proj.beads_dir)

    recipe = resolve_task_recipe(
        issue, task_id=task_id, bead_context=bead_context, timer=timer
    )
    if dry_run and recipe.swarm is not None:
        preview_result = _preview_task_swarm(issue, recipe.swarm)
        _print_urgency(urgency)
        print_approved_tale_hint(proj, issue, project=recipe.macro_project)
        return preview_result
    prompt = render_task_recipe(
        issue,
        recipe,
        task_id=task_id,
        feedback=feedback,
        urgency=urgency,
        dry_run=dry_run,
        timer=timer,
    )
    _print_work_summary(issue, prompt, task_id=task_id)
    _print_urgency(urgency)
    print_approved_tale_hint(proj, issue, project=recipe.macro_project)
    query, research_plan = prompt.query, prompt.research_plan
    if research_plan is not None:
        claim_assignee = research_plan.lead_name
        slots = research_task_work_slots(task_id, issue.assignee, research_plan)
        directive_names = set(research_plan.segment_names)
    else:
        claim_assignee = task_id
        slots = task_work_slots(task_id, issue.assignee)
        directive_names = {task_id}
    bead_assignees = {task_id: issue.assignee}
    try:
        preview = preview_bead_work_launch_selection(
            query,
            slots=slots,
            directive_names=directive_names,
            bead_assignees=bead_assignees,
            task=task_launch(task_id, research_plan),
        )
    except ForcedReuseCleanupError as exc:
        raise TaskBeadWorkError(
            str(exc), refusal=not_started("could not check for earlier agents")
        ) from exc
    assert preview.selection is not None
    selection = preview.selection
    former_live = live_former_delivery(issue.assignee, research_plan, selection)

    if dry_run:
        render_task_cleanup_preview(task_id, preview)
        render_blocked_launch_warning(len(selection.blocked_targets))
        if former_live:
            print(former_owner_still_running(task_id, issue.assignee, former_live))
        elif selection.running_elsewhere:
            print(
                f"Task {task_id} {running_elsewhere_reason(selection)}; "
                "a real launch would start no agent."
            )
        print("\n--- Task prompt (dry run) ---")
        if selection.has_launches and not former_live:
            dry_query = (
                research_plan.prompt_for_launch_names(
                    selection.launch_names, joins_clan=selection.joins_clan
                )
                if research_plan is not None
                else query
            )
        else:
            dry_query = ""
        print(dry_query)
        return TaskWorkResult(
            task_id=task_id,
            agent_name=(
                issue.assignee
                if former_live
                else _active_task_agent_name(
                    claim_assignee,
                    selection,
                    assignee=issue.assignee,
                    is_research=research_plan is not None,
                )
            ),
            launch_state="dry_run",
        )

    if selection.blocked_targets:
        render_task_cleanup_preview(task_id, preview)
        raise TaskBeadWorkError(
            format_blocked_cleanup_error(selection.blocked_targets),
            refusal=not_started("an earlier agent blocks the launch"),
        )

    if former_live:
        print(former_owner_still_running(task_id, issue.assignee, former_live))
        return TaskWorkResult(
            task_id=task_id,
            agent_name=issue.assignee,
            launch_state="already_running",
        )

    if preview.has_destructive_targets or selection.held_targets:
        render_task_cleanup_preview(task_id, preview)
    if preview.has_destructive_targets and not yes_to_all:
        try:
            _confirm_task_cleanup()
        except CleanupDeclinedError:
            print("Aborted.")
            return TaskWorkResult(
                task_id=task_id,
                agent_name=claim_assignee,
                launch_state="declined",
            )

    if not selection.has_launches:
        return _already_running_result(
            task_id,
            claim_assignee,
            selection,
            assignee=issue.assignee,
            is_research=research_plan is not None,
        )

    if not (yes or yes_to_all):
        launch_confirmation = confirm_launch()
        if launch_confirmation is None:
            raise TaskBeadWorkError(
                "refusing agent launch with non-interactive stdin; re-run with "
                "--yes (or --yes-to-all) to proceed non-interactively",
                refusal=not_started("the launch needs a person to confirm it"),
            )
        if not launch_confirmation:
            print("Aborted.")
            return TaskWorkResult(
                task_id=task_id,
                agent_name=claim_assignee,
                launch_state="declined",
            )

    def _read_assignees() -> dict[str, str]:
        assignee = proj.show(task_id).assignee
        if assignee != issue.assignee:
            raise TaskBeadWorkError(
                f"task {task_id} was assigned to {assignee or 'nobody'} after the "
                "cleanup was reviewed; rerun to review it again",
                refusal=not_started("the bead changed hands"),
            )
        return {task_id: assignee}

    def _confirm_grown_cleanup(grown: BeadWorkLaunchSelection) -> None:
        if yes_to_all:
            return
        print("The agents changed since the preview.", file=sys.stderr)
        render_task_cleanup_preview(task_id, CleanupPreview(grown.targets, grown))
        _confirm_task_cleanup()

    def _former_still_runs(current: BeadWorkLaunchSelection) -> bool:
        # A parked member can start between the preview and a later scan.
        return bool(live_former_delivery(issue.assignee, research_plan, current))

    def _render_selection(current: BeadWorkLaunchSelection) -> str:
        if research_plan is None:
            return query
        from sase.bead._task_swarm_references import bind_retry_references

        selected = research_plan.prompt_for_launch_names(
            current.launch_names, joins_clan=current.joins_clan
        )
        return bind_retry_references(selected, current.swarm_retries)

    # The cleanup removes the run records of an earlier launch.
    save_missing_before_launch(task_id)
    run = CleanupRun()
    steps = CleanupSteps(
        revalidate=revalidate_bead_work_launch_selection,
        prepare=prepare_selected_bead_work_force_reuse,
        read_assignees=_read_assignees,
        render=_render_selection,
        confirm=_confirm_grown_cleanup,
        is_done=lambda current: _former_still_runs(current) or not current.has_launches,
    )
    notes = SavedWorkNotes(
        proj,
        run,
        no_push=no_push,
        resume_command=prompt.resume_command(task_id),
    )
    with notes.kept():
        with timer.stage("force_reuse_cleanup"):
            try:
                selection, launch_query = clean_up_for_launch(
                    selection, run=run, steps=steps
                )
            except CleanupDeclinedError:
                print("Aborted.")
                return TaskWorkResult(
                    task_id=task_id,
                    agent_name=claim_assignee,
                    launch_state="declined",
                )
            except ForcedReuseCleanupError as exc:
                raise TaskBeadWorkError(
                    str(exc),
                    refusal=not_started("could not clean up an earlier agent"),
                ) from exc
        if launch_query is None:
            former_live = live_former_delivery(issue.assignee, research_plan, selection)
            if former_live:
                print(former_owner_still_running(task_id, issue.assignee, former_live))
                return TaskWorkResult(
                    task_id=task_id,
                    agent_name=issue.assignee,
                    launch_state="already_running",
                )
            return _already_running_result(
                task_id,
                claim_assignee,
                selection,
                assignee=issue.assignee,
                is_research=research_plan is not None,
            )

        return launch_selected_task(
            proj,
            issue,
            prompt,
            selection,
            launch_query,
            task_id=task_id,
            claim_assignee=claim_assignee,
            notes=notes,
            no_push=no_push,
            close_events=close_events,
            launch_baseline=launch_baseline,
            timer=timer,
        )


def _confirm_task_cleanup() -> None:
    """Ask for the cleanup, or raise if there is no yes."""
    confirmed = confirm_cleanup()
    if confirmed is None:
        raise TaskBeadWorkError(
            "refusing destructive agent cleanup with non-interactive "
            "stdin; re-run with --yes-to-all to proceed non-interactively",
            refusal=not_started("the cleanup needs a person to confirm it"),
        )
    if not confirmed:
        raise CleanupDeclinedError


__all__ = [
    "TaskBeadWorkError",
    "TaskLaunchState",
    "TaskWorkResult",
    "launch_task_bead_work",
]
