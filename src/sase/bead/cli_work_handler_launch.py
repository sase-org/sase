"""Epic bead-work launch planning through preclaim for ``sase bead work``."""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.bead._cli_work_handler_shared import (
    EpicWorkResult,
    epic_bead_assignees,
    ordered_selected_names,
    resume_command,
)
from sase.bead._store_contention import (
    BeadStoreContentionError,
    retry_bead_store_mutation,
)
from sase.bead.cli_work_cleanup import (
    CleanupPreview,
    ForcedReuseCleanupError,
    prepare_selected_bead_work_force_reuse,
    preview_bead_work_launch_selection,
    revalidate_bead_work_launch_selection,
    rollback_work_launch,
)
from sase.bead.cli_work_cleanup_loop import (
    CleanupDeclinedError,
    CleanupRun,
    CleanupSteps,
    clean_up_for_launch,
)
from sase.bead.cli_work_cleanup_types import (
    BeadWorkLaunchSelection,
    NotStarted,
    format_blocked_cleanup_error,
)
from sase.bead.cli_work_context import (
    resolve_patch_launch_context,
    resolve_vcs_launch_context,
)
from sase.bead.cli_work_handler_entry import (
    make_bead_work_timer,
    preload_launch_imports,
)
from sase.bead.cli_work_handler_errors import BeadWorkError
from sase.bead.cli_work_leave_out import blocked_slots, leave_out
from sase.bead.cli_work_name_preflight import (
    preflight_bead_work_launch_names,
)
from sase.bead.cli_work_plan import (
    bead_work_slots,
    confirm_cleanup,
    confirm_launch,
    expected_agent_names,
    nothing_to_launch_message,
    print_work_plan_summary,
    render_blocked_launch_warning,
    render_cleanup_preview,
    render_left_out,
)
from sase.bead.cli_work_plan_snapshot import (
    atomic_copy_epic_plan,
    snapshot_epic_plan,
)
from sase.bead.cli_work_saved_note import SavedWorkNotes
from sase.bead.project import AlreadyReadyError, BeadProject, NotAPlanError

if TYPE_CHECKING:
    from sase.core.runner_slots.queue_roles import QueueRoles
    from sase.macro.queue_directive import QueueCapacity
    from sase.agent.launch_timing import LaunchTimingRecorder
    from sase.bead.operation_context import BeadOperationContext
    from sase.bead.project import EpicPreclaimRollback
    from sase.bead.recovery_submit import RecoveryLaunchGuard
    from sase.bead.work import EpicWorkPlan, PatchLaunchContext, VCSLaunchContext
    from sase.macro.directive_edit import PromptWaitDirective


def launch_epic_bead_work(
    proj: BeadProject,
    epic_id: str,
    *,
    dry_run: bool,
    yes: bool,
    no_push: bool,
    yes_to_all: bool = False,
    defer_push: bool = False,
    before_agent_launch: Callable[[BeadProject, str], Any] | None = None,
    timer: LaunchTimingRecorder | None = None,
    extra_waits: PromptWaitDirective | None = None,
    capacity: QueueCapacity | None = None,
    weight: float | None = None,
    queue_roles: QueueRoles | None = None,
    urgency: int | None = None,
    bead_context: BeadOperationContext | None = None,
    recovery_guard: RecoveryLaunchGuard | None = None,
    planner_artifacts_dir: Path | str | None = None,
    leave_out_stuck: bool = False,
) -> EpicWorkResult:
    """Run the epic bead-work path, returning the structured launch outcome.

    This is the library entry point used both by the CLI and deterministic
    epic approval. It raises :class:`BeadWorkError` instead of terminating the
    process so host-side callers can roll back newly-created epic beads.

    When *recovery_guard* is set, its check runs before any readiness,
    preclaim, cleanup, or launch mutation, and a refusal aborts with
    :class:`BeadWorkError` instead of launching phase workers:

    - A zombie-recovery guard rechecks the shared zombie predicate, so a
      reopened child, a new owner, or a changed close token refuses. It also
      refuses when the plan built from *proj* still has phases to launch: the
      predicate reads the project's primary store, which can lag behind the
      leased store this launch works from.
    - A re-arm guard rechecks the epic re-arm reducer in guard mode, so a
      changed boot, a live owner, or an epic no longer eligible refuses.

    Manual runs never set the guard, so their behavior is unchanged.

    With *planner_artifacts_dir* SASE launches the epic for the agent that
    planned it. Like a recovery, that does not override a cancel of a bead above
    the epic, while a person who launches the epic by hand does.

    With *leave_out_stuck* one agent that cannot be cleared does not stop the
    launch. Its slot and every slot that waits for it are left out, and the
    result lists them in ``not_started``. Without it, any such agent raises.
    """
    if timer is None:
        owned_timer = make_bead_work_timer(epic_id, dry_run=dry_run)
        with owned_timer:
            return launch_epic_bead_work(
                proj,
                epic_id,
                dry_run=dry_run,
                yes=yes,
                no_push=no_push,
                yes_to_all=yes_to_all,
                defer_push=defer_push,
                before_agent_launch=before_agent_launch,
                timer=owned_timer,
                extra_waits=extra_waits,
                capacity=capacity,
                weight=weight,
                queue_roles=queue_roles,
                urgency=urgency,
                bead_context=bead_context,
                recovery_guard=recovery_guard,
                planner_artifacts_dir=planner_artifacts_dir,
                leave_out_stuck=leave_out_stuck,
            )

    if not dry_run:
        preload_launch_imports(timer)

    from sase.agent.launch_bead import known_close_event, launch_close_events
    from sase.bead.changes.origin import resolve_bead_event_origin
    from sase.bead.work import (
        EpicPlanError,
        build_epic_work_plan_from_beads_dir,
        render_multi_prompt,
    )
    from sase.bead.macros import (
        BeadMacroNotFoundError,
        resolve_land_epic_macro,
        resolve_work_phase_macro,
    )

    with timer.stage("macro_lookup"):
        try:
            macro_project = (
                bead_context.project_key
                if bead_context is not None and bead_context.project_key
                else None
            )
            work_phase_macro = resolve_work_phase_macro(project=macro_project)
            land_epic_macro = resolve_land_epic_macro(project=macro_project)
        except (BeadMacroNotFoundError, ValueError) as e:
            raise BeadWorkError(str(e)) from e

    timer.add_fields(resolved_epic_id=epic_id)
    issue = proj.show(epic_id)
    legend_plan = _is_legend_plan(issue, bead_context)
    if recovery_guard is not None:
        with timer.stage("recovery_guard"):
            from sase.bead.recovery_submit import (
                RECOVERY_GUARD_KIND_REARM,
                RECOVERY_GUARD_KIND_ZOMBIE,
                RecoveryGuardError,
                check_recovery_close_token,
            )

            try:
                if recovery_guard.kind == RECOVERY_GUARD_KIND_REARM:
                    from sase.bead.epic_rearm import check_rearm_guard

                    check_rearm_guard(
                        recovery_guard.project,
                        epic_id,
                        recovery_guard.rearm_boot_id,
                    )
                elif recovery_guard.kind == RECOVERY_GUARD_KIND_ZOMBIE:
                    check_recovery_close_token(
                        recovery_guard.project,
                        epic_id,
                        recovery_guard.expected_close_token,
                    )
                else:
                    raise RecoveryGuardError(
                        f"recovery guard for {epic_id} has unknown kind "
                        f"{recovery_guard.kind!r}; refusing the launch"
                    )
            except RecoveryGuardError as e:
                raise BeadWorkError(str(e)) from e
    with timer.stage("work_plan_build"):
        try:
            plan = build_epic_work_plan_from_beads_dir(proj.beads_dir, epic_id)
        except EpicPlanError as e:
            raise BeadWorkError(str(e)) from e
    if recovery_guard is not None:
        _refuse_zombie_recovery_with_phases(recovery_guard, plan)
    # Read before anything slow, so a cancel from here on stops the launch.
    launch_bead_ids = [*plan.phase_bead_ids, plan.epic_id]
    close_events = launch_close_events(
        proj.beads_dir,
        launch_bead_ids,
        deliberate=(
            planner_artifacts_dir is None
            and recovery_guard is None
            and resolve_bead_event_origin() == "human"
        ),
    )
    if planner_artifacts_dir is not None:
        known = known_close_event(planner_artifacts_dir)
        if known is not None:
            close_events = {**dict.fromkeys(launch_bead_ids, known), **close_events}

    vcs_context: VCSLaunchContext | None = None
    patch_context: PatchLaunchContext | None = None
    with timer.stage("vcs_context"):
        if issue.changespec_name:
            try:
                if bead_context is None:
                    patch_context = resolve_patch_launch_context(
                        changespec_name=issue.changespec_name,
                        bug_id=issue.changespec_bug_id,
                    )
                else:
                    patch_context = resolve_patch_launch_context(
                        changespec_name=issue.changespec_name,
                        bug_id=issue.changespec_bug_id,
                        bead_context=bead_context,
                    )
            except ValueError as e:
                raise BeadWorkError(str(e)) from e
        else:
            vcs_context = (
                resolve_vcs_launch_context()
                if bead_context is None
                else resolve_vcs_launch_context(bead_context=bead_context)
            )

    from sase.bead.work_queue_capacity import (
        EpicQueueCapacityConflictError,
        format_multiplier_capacity_line,
        format_raised_capacity_line,
        read_machine_limit,
        resolve_epic_queue_capacities,
    )
    from sase.bead.work_queue_flags import queue_role_summaries, urgency_summaries
    from sase.macro.directives import DirectiveError
    from sase.macro.queue_directive import QueueCapacityMultiplier
    from sase.macro.role_directive import require_project_queue_roles

    launch_context = vcs_context or patch_context
    project = macro_project or (launch_context.project_name if launch_context else None)
    with timer.stage("queue_capacity_preflight"):
        try:
            queue_capacities = resolve_epic_queue_capacities(
                plan,
                work_phase_macro,
                land_epic_macro,
                capacity,
                weight=weight,
                queue_roles=queue_roles,
                urgency=urgency,
                project=project,
            )
            require_project_queue_roles(queue_capacities.queue_roles, project)
        except (EpicQueueCapacityConflictError, DirectiveError) as e:
            raise BeadWorkError(str(e)) from e

    from sase.agent.names import get_reserved_clan_names

    declare_clan = plan.epic_id not in get_reserved_clan_names()
    rendered_capacity = capacity if not queue_capacities.segment_capacity else None
    rendered_segment_capacity = queue_capacities.segment_capacity or None

    def _render_prompt(*, launch_names: frozenset[str] | None = None) -> str:
        from sase.macro.directive_edit import (
            apply_inherited_agent_tab,
            inherited_agent_tab,
        )

        # Lineage inheritance (R2): an EpicApproval approve runs
        # ``sase bead work`` from the planner's tab, so every phase and land
        # segment carries it. Session-attach and explicit-``%tab`` segments
        # keep their own routing per the shared skip rules.
        return apply_inherited_agent_tab(
            render_multi_prompt(
                plan,
                work_phase_macro=work_phase_macro,
                land_epic_macro=land_epic_macro,
                vcs_context=vcs_context,
                patch_context=patch_context,
                declare_clan=declare_clan,
                launch_names=launch_names,
                extra_waits=extra_waits,
                capacity=rendered_capacity,
                weight=weight,
                queue_roles=queue_capacities.queue_roles,
                urgency=urgency,
                segment_capacity=rendered_segment_capacity,
                legend_plan=legend_plan,
            ),
            inherited_agent_tab(),
        )

    with timer.stage("prompt_render"):
        query = _render_prompt()

    if issue.is_ready_to_work:
        print(f"Epic {epic_id} is already ready; retrying remaining non-closed phases.")
    print_work_plan_summary(epic_id, issue.title, plan)
    if isinstance(capacity, QueueCapacityMultiplier):
        print(format_multiplier_capacity_line(capacity, queue_capacities.machine_limit))
    for entry in queue_capacities.raised:
        print(format_raised_capacity_line(entry))
    for line in urgency_summaries(urgency, read_machine_limit()):
        print(line)
    for line in queue_role_summaries(
        queue_capacities.queue_roles, queue_capacities.machine_limit
    ):
        print(line)

    preview: CleanupPreview
    with timer.stage("bead_assignee_reads", bead_count=1 + len(plan.phase_bead_ids)):
        bead_assignees = epic_bead_assignees(proj, plan)
    try:
        slots = bead_work_slots(plan)
        with timer.stage("initial_selection", slot_count=len(slots)):
            preview = preview_bead_work_launch_selection(
                query,
                slots=slots,
                directive_names=expected_agent_names(plan),
                bead_assignees=bead_assignees,
                timer=timer,
            )
    except ForcedReuseCleanupError as e:
        raise BeadWorkError(str(e)) from e
    assert preview.selection is not None
    selection = preview.selection
    blocked_count = len(selection.blocked_targets)
    not_started: tuple[NotStarted, ...] = ()
    if leave_out_stuck and blocked_count:
        blocked = selection.blocked_targets
        selection, not_started = leave_out(selection, plan, blocked_slots(selection))
        preview = CleanupPreview(
            targets=(*blocked, *selection.targets), selection=selection
        )
    resume = resume_command(
        epic_id,
        capacity=capacity,
        weight=weight,
        queue_roles=queue_roles,
        urgency=urgency,
    )
    timer.add_fields(
        selected_owner_count=len(selection.launch_names),
        preserved_owner_count=len(selection.preserved_names),
        cleanup_owner_count=len(selection.destructive_targets),
        blocked_owner_count=blocked_count,
    )

    if dry_run:
        render_cleanup_preview(epic_id, preview)
        if selection.has_launches and not_started:
            render_left_out(not_started, resume_command=resume)
        else:
            render_blocked_launch_warning(blocked_count)
        dry_query = _render_prompt(launch_names=selection.launch_names)
        print("\n--- Multi-prompt (dry run) ---")
        print(dry_query)
        return EpicWorkResult(
            epic_id=epic_id,
            launch_state="dry_run",
            launched_agent_names=ordered_selected_names(plan, selection.launch_names),
            preserved_agent_names=selection.preserved_names,
            not_started=not_started,
        )

    if not_started and not selection.has_launches:
        render_cleanup_preview(epic_id, preview)
        return _blocked_result(epic_id, selection, not_started)

    if selection.blocked_targets:
        render_cleanup_preview(epic_id, preview)
        raise BeadWorkError(format_blocked_cleanup_error(selection.blocked_targets))

    def _confirm_cleanup() -> None:
        if yes_to_all:
            return
        cleanup_confirmation = confirm_cleanup()
        if cleanup_confirmation is None:
            raise BeadWorkError(
                "refusing destructive agent cleanup with non-interactive "
                "stdin; re-run with --yes-to-all to proceed non-interactively"
            )
        if not cleanup_confirmation:
            raise CleanupDeclinedError

    def _confirm_grown_cleanup(grown: BeadWorkLaunchSelection) -> None:
        print("The agents changed since the preview.", file=sys.stderr)
        render_cleanup_preview(epic_id, CleanupPreview(grown.targets, grown))
        _confirm_cleanup()

    def _declined() -> EpicWorkResult:
        print("Aborted.")
        return EpicWorkResult(
            epic_id=epic_id,
            launch_state="declined",
            preserved_agent_names=selection.preserved_names,
        )

    if selection.destructive_targets or selection.held_targets or not_started:
        render_cleanup_preview(epic_id, preview)
    if selection.destructive_targets:
        try:
            _confirm_cleanup()
        except CleanupDeclinedError:
            return _declined()

    if not selection.has_launches:
        print(
            nothing_to_launch_message(
                f"Epic {epic_id}",
                selection,
                otherwise="already has matching active work",
            )
        )
        return EpicWorkResult(
            epic_id=epic_id,
            launch_state="already_running",
            preserved_agent_names=selection.preserved_names,
        )

    if not (yes or yes_to_all):
        launch_confirmation = confirm_launch()
        if launch_confirmation is None:
            raise BeadWorkError(
                "refusing agent launch with non-interactive stdin; re-run with "
                "--yes (or --yes-to-all) to proceed non-interactively"
            )
        if not launch_confirmation:
            return _declined()

    run = CleanupRun(not_started=not_started)

    def _read_assignees() -> dict[str, str]:
        with timer.stage(
            "bead_assignee_reads", bead_count=1 + len(plan.phase_bead_ids)
        ):
            return epic_bead_assignees(proj, plan)

    steps = CleanupSteps(
        revalidate=revalidate_bead_work_launch_selection,
        prepare=prepare_selected_bead_work_force_reuse,
        read_assignees=_read_assignees,
        render=lambda current: _render_prompt(launch_names=current.launch_names),
        confirm=_confirm_grown_cleanup,
    )
    notes = SavedWorkNotes(
        proj,
        run,
        no_push=no_push or defer_push,
        resume_command=resume,
        may_vanish=before_agent_launch is not None,
    )
    with notes.kept():
        with timer.stage("force_reuse_cleanup"):
            try:
                selection, cleaned_query = clean_up_for_launch(
                    selection,
                    run=run,
                    steps=steps,
                    leave_out_of=plan if leave_out_stuck else None,
                    timer=timer,
                )
            except CleanupDeclinedError:
                return _declined()
            except ForcedReuseCleanupError as e:
                raise BeadWorkError(str(e)) from e
        if cleaned_query is None:
            if run.not_started:
                return _blocked_result(epic_id, selection, run.not_started)
            print(
                nothing_to_launch_message(
                    f"Epic {epic_id}",
                    selection,
                    otherwise="already has matching active work",
                )
            )
            return EpicWorkResult(
                epic_id=epic_id,
                launch_state="already_running",
                preserved_agent_names=selection.preserved_names,
            )
        query = cleaned_query

        try:
            preflight_bead_work_launch_names(
                selection.launch_names,
                resume_command=resume,
                timer=timer,
            )
        except ForcedReuseCleanupError as e:
            raise BeadWorkError(str(e)) from e

        with timer.stage("plan_snapshot"):
            plan_snapshot = snapshot_epic_plan(
                proj,
                epic_id,
                plan_ref=issue.design,
                launch_context=patch_context or vcs_context,
                copy_plan=atomic_copy_epic_plan,
            )

        phase_assignments = [
            (assignment.bead_id, assignment.agent_name)
            for wave in plan.waves
            for assignment in wave
            if assignment.agent_name in selection.launch_names
        ]
        marked_ready_this_run = False
        rollback_preclaims: tuple[EpicPreclaimRollback, ...] = ()
        if not issue.is_ready_to_work:
            try:
                with timer.stage("mark_ready"):
                    retry_bead_store_mutation(
                        lambda: proj.mark_ready_to_work(epic_id),
                        beads_dir=proj.beads_dir,
                        what=f"mark epic {epic_id} ready to work",
                        resume_command=resume,
                    )
                    marked_ready_this_run = True
            except AlreadyReadyError:
                marked_ready_this_run = False
            except (
                BeadStoreContentionError,
                KeyError,
                NotAPlanError,
                ValueError,
            ) as exc:
                raise BeadWorkError(str(exc)) from exc
        try:
            with timer.stage("preclaim"):
                rollback_preclaims = retry_bead_store_mutation(
                    lambda: proj.preclaim_epic_work(
                        epic_id,
                        phase_assignments,
                        (
                            plan.land_agent_name
                            if plan.land_agent_name in selection.launch_names
                            else None
                        ),
                    ),
                    beads_dir=proj.beads_dir,
                    what=f"preclaim epic {epic_id}",
                    resume_command=resume,
                )
        except (BeadStoreContentionError, KeyError, NotAPlanError, ValueError) as exc:
            rollback_work_launch(
                proj,
                epic_id,
                marked_ready_this_run=marked_ready_this_run,
                rollback_preclaims=rollback_preclaims,
                no_push=True,
            )
            raise BeadWorkError(str(exc)) from exc

        # From here on every commit of the launch includes the notes.
        notes.add_to_launch()

        from sase.bead.cli_work_handler_publish import (
            publish_epic_work_graph_and_launch,
        )

        result = publish_epic_work_graph_and_launch(
            proj,
            epic_id,
            plan=plan,
            issue=issue,
            selection=selection,
            query=query,
            plan_snapshot=plan_snapshot,
            marked_ready_this_run=marked_ready_this_run,
            rollback_preclaims=rollback_preclaims,
            patch_context=patch_context,
            vcs_context=vcs_context,
            timer=timer,
            capacity=capacity,
            weight=weight,
            queue_roles=queue_roles,
            urgency=urgency,
            no_push=no_push,
            defer_push=defer_push,
            close_events=close_events,
            before_agent_launch=before_agent_launch,
        )
        return replace(result, not_started=run.not_started)


def _blocked_result(
    epic_id: str,
    selection: BeadWorkLaunchSelection,
    not_started: tuple[NotStarted, ...],
) -> EpicWorkResult:
    """Report that everything left to launch waits for a stuck agent."""
    return EpicWorkResult(
        epic_id=epic_id,
        launch_state="blocked",
        preserved_agent_names=selection.preserved_names,
        not_started=not_started,
    )


def _refuse_zombie_recovery_with_phases(
    guard: RecoveryLaunchGuard, plan: EpicWorkPlan
) -> None:
    """Refuse a zombie recovery that would launch anything but the land agent."""
    from sase.bead.recovery_submit import RECOVERY_GUARD_KIND_ZOMBIE

    if guard.kind != RECOVERY_GUARD_KIND_ZOMBIE or not any(plan.waves):
        return
    phases = ", ".join(assignment.bead_id for wave in plan.waves for assignment in wave)
    raise BeadWorkError(
        f"recovery guard refused {plan.epic_id}: the checkout's bead store still "
        f"has open phases ({phases}), and a zombie recovery launches only the "
        "land agent"
    )


def _is_legend_plan(issue: Any, bead_context: Any) -> bool:
    """Read the linked plan tier for prompt guidance, degrading on old links."""
    if not getattr(issue, "design", ""):
        return False
    workspace = getattr(bead_context, "primary_workspace", None) or Path.cwd()
    try:
        from sase.bead.cli_detail_context import plan_reference_roots
        from sase.sdd.plan_ref_display import describe_design_reference
        from sase.sdd.plan_tiers import cached_plan_tier

        display = describe_design_reference(
            issue.design,
            roots=plan_reference_roots(workspace),
            cwd=workspace,
        )
        return (
            display.resolved_path is not None
            and cached_plan_tier(display.resolved_path) == "legend"
        )
    except (OSError, RuntimeError, ValueError):
        return False


__all__ = [
    "launch_epic_bead_work",
]
