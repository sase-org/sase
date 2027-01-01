"""Standalone task-bead orchestration for ``sase bead work``."""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from sase.bead.standing import is_run_request, scheduler_managed
from sase.bead._work_sase_block_errors import (
    SaseBlockCompileError,
    SaseBlockRecipeError,
)
from sase.bead._store_contention import (
    BeadStoreContentionError,
    retry_bead_store_mutation,
)
from sase.bead.changes.origin import bead_event_origin
from sase.bead.contributions import save_missing_before_launch
from sase.bead.cli_work_cleanup import (
    ForcedReuseCleanupError,
    prepare_selected_bead_work_force_reuse,
    preview_bead_work_launch_selection,
    revalidate_bead_work_launch_selection,
    rollback_task_work_launch,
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
from sase.bead.cli_work_commit import (
    TaskLaunchCheckpointError,
    checkpoint_task_work_launch,
)
from sase.bead.cli_work_context import resolve_task_vcs_launch_context
from sase.bead.cli_work_launch import launch_bead_work_agents
from sase.bead.cli_work_name_preflight import (
    explain_bead_work_launch_name_collision,
    preflight_bead_work_launch_names,
)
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
from sase.bead.cli_work_task_slots import (
    former_owner_still_running,
    live_former_delivery,
    research_task_work_slots,
    running_elsewhere_reason,
    task_launch,
    task_work_slots,
)
from sase.bead.launch_refusal import LaunchRefusal
from sase.bead.model import IssueType, Status

if TYPE_CHECKING:
    from sase.agent.launch_timing import LaunchTimingRecorder
    from sase.bead.changes.session import LaunchBeadBaseline
    from sase.bead.cli_work_cleanup_types import BeadWorkLaunchSelection
    from sase.bead.operation_context import BeadOperationContext
    from sase.bead.project import BeadProject
    from sase.bead.task_swarm_types import TaskSwarmPlan
    from sase.bead.work_types import ResearchPromptPlan
    from sase.core.bead_changes_facade import BeadSessionRole


type TaskLaunchState = Literal[
    "already_running",
    "already_true",
    "declined",
    "dry_run",
    "in_review",
    "launched",
]


_CHECKPOINT_FAILED = "could not publish the launch checkpoint"
_RENUMBERED = "the bead was renumbered during the launch"


def _task_output_title(issue: Any) -> str:
    """Return a terminal-safe title for task work launch messages."""
    return issue_output_title(issue)


@dataclass(frozen=True)
class TaskWorkResult:
    """Outcome of one standalone task-bead work request."""

    task_id: str
    agent_name: str
    launch_state: TaskLaunchState
    workspace_num: int | None = None

    @property
    def launched(self) -> bool:
        return self.launch_state == "launched"


class TaskBeadWorkError(RuntimeError):
    """A recoverable standalone task-bead launch failure.

    ``refusal`` is set only where the launcher knows that it started no agent.
    Without it, an agent may be running.
    """

    def __init__(self, message: str, *, refusal: LaunchRefusal | None = None) -> None:
        super().__init__(message)
        self.refusal = refusal


def _not_started(reason: str) -> LaunchRefusal:
    """Return the refusal of a launch that this machine could not start now."""
    return LaunchRefusal("environment", reason)


def _render_refusal(exc: Exception) -> LaunchRefusal:
    """Classify a failed render, before its cause is lost in a launch error."""
    if isinstance(exc, SaseBlockRecipeError):
        return LaunchRefusal("recipe", exc.safe_reason)
    if isinstance(exc, SaseBlockCompileError):
        return _not_started(exc.safe_reason)
    return _not_started("could not render the task prompt")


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
    print_planned_task_swarm(issue.id, _task_output_title(issue), swarm)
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


def _is_legacy_research_task(issue: Any) -> bool:
    """Return whether *issue* is a stored research bead without a usable recipe."""
    return (
        issue.issue_type is IssueType.TASK
        and getattr(issue, "task_type", "") == "bob"
        and isinstance(getattr(issue, "task_type_fields", None), dict)
        and issue.task_type_fields.get("mode") == "research"
    )


def launch_task_bead_work(
    proj: BeadProject,
    task_id: str,
    *,
    dry_run: bool,
    yes: bool,
    no_push: bool,
    yes_to_all: bool = False,
    feedback: str | None = None,
    timer: LaunchTimingRecorder | None = None,
    bead_context: BeadOperationContext | None = None,
) -> TaskWorkResult:
    """Validate, checkpoint, and launch a task's worker or swarm."""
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
                timer=owned_timer,
                bead_context=bead_context,
            )

    from sase.bead.changes.session import (
        read_launch_baseline,
        seed_launch_baselines,
    )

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
            refusal=_not_started("the bead is not a task"),
        )
    if is_run_request(issue):
        from sase.bead.cli_work_run import launch_requested_run

        return launch_requested_run(issue, dry_run=dry_run, yes=yes or yes_to_all)
    if scheduler_managed(issue):
        named = issue.works_on.bead_id if issue.works_on else issue.id
        raise TaskBeadWorkError(
            f"{task_id} is managed by the scheduler. Use `sase standing start {named}`.",
            refusal=_not_started("the scheduler starts this bead"),
        )
    if issue.status not in {Status.OPEN, Status.READY, Status.IN_PROGRESS}:
        raise TaskBeadWorkError(
            f"task {task_id} cannot be launched from status={issue.status.value}; "
            "expected open, ready, or recoverable in_progress",
            refusal=_not_started("the bead was no longer open"),
        )

    from sase.agent.launch_bead import launch_close_events
    from sase.bead.changes.origin import resolve_bead_event_origin
    from sase.bead.task_launch import TaskLaunchBlocked
    from sase.core.bead_read_facade import active_blocker_ids

    # Read before anything slow, so a cancel from here on stops the launch.
    close_events = launch_close_events(
        proj.beads_dir,
        [task_id],
        deliberate=resolve_bead_event_origin() == "human",
    )

    blockers = active_blocker_ids(proj.beads_dir, task_id)
    if blockers:
        blocked = TaskLaunchBlocked(task_id, blockers)
        blocked.refusal = LaunchRefusal("blocked", f"waiting on {blockers[0]}")
        raise blocked

    from sase.bead.work import (
        render_task_prompt,
        research_task_work_segment_env,
        task_model_directive_value,
        task_work_segment_env,
    )
    from sase.bead.work_types import ResearchPromptPlan
    from sase.bead.macros import (
        BeadMacroNotFoundError,
        resolve_work_task_macro,
    )
    from sase.bead.task_swarm_plan import plan_task_swarm
    from sase.bead.work_task_swarm import check_swarm_fingerprint, compile_task_swarm
    from sase.bead.work_sase_block import (
        CompiledSaseBlock,
        compile_sase_block_task_prompt,
        has_sase_block,
    )
    from sase.macro._exceptions import MacroError

    macro_project = (
        bead_context.project_key
        if bead_context is not None and bead_context.project_key
        else None
    )
    sase_block_mode = has_sase_block(issue)
    if not sase_block_mode and _is_legacy_research_task(issue):
        raise TaskBeadWorkError(
            f"task {task_id} is a legacy bob research task without a sase_block "
            "recipe and cannot launch; add a sase fence with a declared swarm "
            "(for example `#research_swarm`) to the task description and retry. "
            "Legacy `mode=research` without a recipe never launches as a generic "
            "single worker.",
            refusal=LaunchRefusal("recipe", "the task has no sase block"),
        )
    work_task_macro = None
    if not sase_block_mode:
        with timer.stage("macro_lookup"):
            try:
                work_task_macro = resolve_work_task_macro(project=macro_project)
            except (BeadMacroNotFoundError, ValueError) as exc:
                raise TaskBeadWorkError(
                    str(exc),
                    refusal=_not_started("no work macro is available on this machine"),
                ) from exc
    with timer.stage("vcs_context"):
        try:
            vcs_context = (
                resolve_task_vcs_launch_context()
                if bead_context is None
                else resolve_task_vcs_launch_context(bead_context=bead_context)
            )
        except ValueError as exc:
            raise TaskBeadWorkError(
                str(exc), refusal=_not_started("could not resolve the project checkout")
            ) from exc

    swarm = None
    project = macro_project or vcs_context.project_name
    if sase_block_mode:
        with timer.stage("swarm_plan"):
            swarm = plan_task_swarm(
                issue.task_type_fields["sase_block"],
                bead_id=task_id,
                project=project,
                size=issue.size,
            )
    try:
        check_swarm_fingerprint(issue, swarm)
    except SaseBlockCompileError as exc:
        raise TaskBeadWorkError(str(exc), refusal=_render_refusal(exc)) from exc
    if dry_run and swarm is not None:
        return _preview_task_swarm(issue, swarm)

    research_plan: ResearchPromptPlan | None = None
    compiled_block: CompiledSaseBlock | None = None
    with timer.stage("prompt_render"):
        try:
            if swarm is not None:
                research_plan = compile_task_swarm(
                    issue,
                    swarm,
                    project=project,
                    vcs_context=vcs_context,
                    feedback=feedback,
                )
                query = research_plan.query
            elif sase_block_mode:
                compiled_block = compile_sase_block_task_prompt(
                    issue,
                    vcs_context=vcs_context,
                    macro_project=macro_project,
                    feedback=feedback,
                    dry_run=dry_run,
                )
                query = compiled_block.query
                research_plan = compiled_block.swarm_plan
            else:
                assert work_task_macro is not None
                query = render_task_prompt(
                    task_id,
                    model=issue.model,
                    size=issue.size,
                    work_task_macro=work_task_macro,
                    vcs_context=vcs_context,
                    feedback=feedback,
                )
        except (MacroError, ValueError) as exc:
            raise TaskBeadWorkError(str(exc), refusal=_render_refusal(exc)) from exc

    model = (
        compiled_block.model
        if compiled_block is not None
        else task_model_directive_value(issue.model, size=issue.size)
    )
    display_title = _task_output_title(issue)
    if swarm is not None:
        print_planned_task_swarm(task_id, display_title, swarm)
    elif research_plan is not None:
        print_task_swarm_work_summary(
            task_id,
            display_title,
            clan=research_plan.clan,
            agent_names=research_plan.segment_names,
        )
    else:
        print_task_work_summary(task_id, display_title, model=model)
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
            str(exc), refusal=_not_started("could not check for earlier agents")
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
            refusal=_not_started("an earlier agent blocks the launch"),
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
                refusal=_not_started("the launch needs a person to confirm it"),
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
                refusal=_not_started("the bead changed hands"),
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

        prompt = research_plan.prompt_for_launch_names(
            current.launch_names, joins_clan=current.joins_clan
        )
        return bind_retry_references(prompt, current.swarm_retries)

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
        proj, run, no_push=no_push, resume_command=f"sase bead work {task_id}"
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
                    refusal=_not_started("could not clean up an earlier agent"),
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

        try:
            preflight_bead_work_launch_names(
                selection.launch_names,
                resume_command=f"sase bead work {task_id}",
                timer=timer,
            )
        except ForcedReuseCleanupError as exc:
            raise TaskBeadWorkError(
                str(exc), refusal=_not_started("the agent name is not free")
            ) from exc

        prior_status = issue.status
        prior_assignee = issue.assignee
        claim_assignee = selection.swarm_retries.get(claim_assignee, claim_assignee)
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
                    resume_command=f"sase bead work {task_id}",
                )
        except (BeadStoreContentionError, KeyError, ValueError) as exc:
            raise TaskBeadWorkError(
                str(exc), refusal=_not_started("could not claim the bead")
            ) from exc

        # From here on every commit of the launch includes the notes.
        notes.add_to_launch()

        task_relocations: tuple[Any, ...] = ()
        try:
            with timer.stage("graph_publication"):
                checkpoint_result = checkpoint_task_work_launch(
                    proj.beads_dir,
                    task_id,
                    no_push=no_push,
                    timer=timer,
                )
                task_relocations = tuple(
                    getattr(checkpoint_result, "bead_relocations", ())
                )
        except TaskLaunchCheckpointError as exc:
            rollback_task_work_launch(
                proj,
                task_id,
                prior_status=prior_status,
                prior_assignee=prior_assignee,
                no_push=no_push,
            )
            raise TaskBeadWorkError(
                str(exc), refusal=_not_started(_CHECKPOINT_FAILED)
            ) from exc
        except Exception as exc:
            rollback_task_work_launch(
                proj,
                task_id,
                prior_status=prior_status,
                prior_assignee=prior_assignee,
                no_push=no_push,
            )
            raise TaskBeadWorkError(
                f"task launch checkpoint failed before agent launch for {task_id}: {exc}",
                refusal=_not_started(_CHECKPOINT_FAILED),
            ) from exc

        if task_relocations:
            from sase.bead.relocation import (
                relocations_for_subtree,
                resolve_own_bead_id,
            )

            own_relocations = relocations_for_subtree(task_id, task_relocations)
            try:
                moved_task_id = resolve_own_bead_id(proj.show, issue, own_relocations)
            except ValueError as exc:
                if _pre_publication_task_still_matches(proj, issue, task_id):
                    rollback_task_work_launch(
                        proj,
                        task_id,
                        prior_status=prior_status,
                        prior_assignee=prior_assignee,
                        no_push=no_push,
                    )
                raise TaskBeadWorkError(
                    f"task launch publication relocated {task_id} but the moved "
                    f"task could not be located: {exc}. "
                    "For broader diagnostics, run `sase doctor -v`.",
                    refusal=_not_started(_RENUMBERED),
                ) from exc
            if moved_task_id != task_id:
                rollback_task_work_launch(
                    proj,
                    moved_task_id,
                    prior_status=prior_status,
                    prior_assignee=prior_assignee,
                    no_push=no_push,
                )
                raise TaskBeadWorkError(
                    f"task {task_id} was renumbered to {moved_task_id} "
                    "during publication; "
                    f"resume with: sase bead work {moved_task_id}",
                    refusal=_not_started(_RENUMBERED),
                )

        launched_names = (
            tuple(
                name
                for name in research_plan.segment_names
                if name in selection.launch_names
            )
            if research_plan is not None
            else (task_id,)
        )
        segment_extra_env = (
            research_task_work_segment_env(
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
            if research_plan is not None
            else task_work_segment_env(
                task_id,
                size=issue.size,
                is_planner=(
                    compiled_block.is_planner if compiled_block is not None else None
                ),
                close_events=close_events,
            )
        )
        expected_names = (
            set(selection.launch_names) if research_plan is not None else {task_id}
        )
        expected_count = len(expected_names)

        try:
            with timer.stage("agent_launch"):
                results = launch_bead_work_agents(
                    launch_query,
                    segment_extra_env=segment_extra_env,
                    expected_names=expected_names,
                    launch_context=vcs_context,
                )
        except Exception as exc:
            launched_results = list(getattr(exc, "results", []))
            rollback_task_work_launch(
                proj,
                task_id,
                prior_status=prior_status,
                prior_assignee=prior_assignee,
                no_push=no_push,
                launched_results=launched_results,
            )
            resume_command = f"sase bead work {task_id}"
            collision_detail = explain_bead_work_launch_name_collision(
                exc,
                selection.launch_names,
                resume_command=resume_command,
                timer=timer,
            )
            detail = collision_detail if collision_detail is not None else str(exc)
            raise TaskBeadWorkError(
                f"agent launch failed for task {task_id}: {detail}\n"
                "For broader diagnostics, run `sase doctor -v`."
            ) from exc

        if len(results) != expected_count:
            rollback_task_work_launch(
                proj,
                task_id,
                prior_status=prior_status,
                prior_assignee=prior_assignee,
                no_push=no_push,
                launched_results=results,
            )
            raise TaskBeadWorkError(
                f"agent launch failed for task {task_id}: expected {expected_count} "
                f"task agent(s), but launcher returned {len(results)} results"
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


def _confirm_task_cleanup() -> None:
    """Ask for the cleanup, or raise if there is no yes."""
    confirmed = confirm_cleanup()
    if confirmed is None:
        raise TaskBeadWorkError(
            "refusing destructive agent cleanup with non-interactive "
            "stdin; re-run with --yes-to-all to proceed non-interactively",
            refusal=_not_started("the cleanup needs a person to confirm it"),
        )
    if not confirmed:
        raise CleanupDeclinedError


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


__all__ = [
    "TaskBeadWorkError",
    "TaskLaunchState",
    "TaskWorkResult",
    "launch_task_bead_work",
]
