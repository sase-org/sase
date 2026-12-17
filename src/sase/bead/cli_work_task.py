"""Standalone task-bead orchestration for ``sase bead work``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from sase.bead._store_contention import (
    BeadStoreContentionError,
    retry_bead_store_mutation,
)
from sase.bead.cli_work_cleanup import (
    BeadWorkSlot,
    ForcedReuseCleanupError,
    prepare_selected_bead_work_force_reuse,
    preview_bead_work_launch_selection,
    revalidate_bead_work_launch_selection,
    rollback_task_work_launch,
)
from sase.bead.cli_work_cleanup_types import format_blocked_cleanup_error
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
    print_task_work_summary,
    render_blocked_launch_warning,
    render_task_cleanup_preview,
)
from sase.bead.model import IssueType, Status

if TYPE_CHECKING:
    from sase.agent.launch_timing import LaunchTimingRecorder
    from sase.bead.operation_context import BeadOperationContext
    from sase.bead.project import BeadProject


type TaskLaunchState = Literal[
    "already_running",
    "declined",
    "dry_run",
    "launched",
]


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
    """A recoverable standalone task-bead launch failure."""


def _task_work_slots(task_id: str, assignee: str) -> tuple[BeadWorkSlot, ...]:
    slots = [
        BeadWorkSlot(
            slot_id=task_id,
            owner_name=task_id,
            expected_bead_id=task_id,
            launch_name=task_id,
        )
    ]
    if assignee and assignee != task_id:
        slots.append(
            BeadWorkSlot(
                slot_id=task_id,
                owner_name=assignee,
                expected_bead_id=task_id,
                launch_name=task_id,
            )
        )
    return tuple(slots)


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
    """Validate, checkpoint, and launch one deterministic task worker."""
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

    issue = proj.show(task_id)
    if issue.issue_type is not IssueType.TASK:
        raise TaskBeadWorkError(
            f"sase bead work task launches require a task bead "
            f"(got {issue.issue_type.value} for {task_id})"
        )
    if issue.status not in {Status.OPEN, Status.READY, Status.IN_PROGRESS}:
        raise TaskBeadWorkError(
            f"task {task_id} cannot be launched from status={issue.status.value}; "
            "expected open, ready, or recoverable in_progress"
        )

    from sase.bead.task_launch import TaskLaunchBlocked
    from sase.core.bead_read_facade import active_blocker_ids

    blockers = active_blocker_ids(proj.beads_dir, task_id)
    if blockers:
        raise TaskLaunchBlocked(task_id, blockers)

    from sase.bead.work import (
        render_task_prompt,
        task_model_directive_value,
        task_work_segment_env,
    )
    from sase.bead.macros import (
        BeadMacroNotFoundError,
        resolve_work_task_macro,
    )

    with timer.stage("macro_lookup"):
        try:
            macro_project = (
                bead_context.project_key
                if bead_context is not None and bead_context.project_key
                else None
            )
            work_task_macro = resolve_work_task_macro(project=macro_project)
        except (BeadMacroNotFoundError, ValueError) as exc:
            raise TaskBeadWorkError(str(exc)) from exc
    with timer.stage("vcs_context"):
        try:
            vcs_context = (
                resolve_task_vcs_launch_context()
                if bead_context is None
                else resolve_task_vcs_launch_context(bead_context=bead_context)
            )
        except ValueError as exc:
            raise TaskBeadWorkError(str(exc)) from exc
    with timer.stage("prompt_render"):
        try:
            query = render_task_prompt(
                task_id,
                model=issue.model,
                size=issue.size,
                work_task_macro=work_task_macro,
                vcs_context=vcs_context,
                feedback=feedback,
            )
        except ValueError as exc:
            raise TaskBeadWorkError(str(exc)) from exc

    model = task_model_directive_value(issue.model, size=issue.size)
    print_task_work_summary(task_id, issue.title, model=model)
    slots = _task_work_slots(task_id, issue.assignee)
    bead_assignees = {task_id: issue.assignee}
    try:
        preview = preview_bead_work_launch_selection(
            query,
            slots=slots,
            directive_names={task_id},
            bead_assignees=bead_assignees,
        )
    except ForcedReuseCleanupError as exc:
        raise TaskBeadWorkError(str(exc)) from exc
    assert preview.selection is not None
    selection = preview.selection

    if dry_run:
        render_task_cleanup_preview(task_id, preview)
        render_blocked_launch_warning(len(selection.blocked_targets))
        print("\n--- Task prompt (dry run) ---")
        print(query if selection.has_launches else "")
        return TaskWorkResult(
            task_id=task_id,
            agent_name=selection.preserved_names[0]
            if selection.preserved_names
            else task_id,
            launch_state="dry_run",
        )

    if selection.blocked_targets:
        render_task_cleanup_preview(task_id, preview)
        raise TaskBeadWorkError(format_blocked_cleanup_error(selection.blocked_targets))

    if preview.has_destructive_targets:
        render_task_cleanup_preview(task_id, preview)
        if not yes_to_all:
            cleanup_confirmation = confirm_cleanup()
            if cleanup_confirmation is None:
                raise TaskBeadWorkError(
                    "refusing destructive agent cleanup with non-interactive "
                    "stdin; re-run with --yes-to-all to proceed non-interactively"
                )
            if not cleanup_confirmation:
                print("Aborted.")
                return TaskWorkResult(
                    task_id=task_id,
                    agent_name=task_id,
                    launch_state="declined",
                )

    if not selection.has_launches:
        agent_name = (
            selection.preserved_names[0] if selection.preserved_names else task_id
        )
        print(
            f"Task {task_id} is already assigned to live agent "
            f"{agent_name}; no new agent was launched."
        )
        return TaskWorkResult(
            task_id=task_id,
            agent_name=agent_name,
            launch_state="already_running",
        )

    if not (yes or yes_to_all):
        launch_confirmation = confirm_launch()
        if launch_confirmation is None:
            raise TaskBeadWorkError(
                "refusing agent launch with non-interactive stdin; re-run with "
                "--yes (or --yes-to-all) to proceed non-interactively"
            )
        if not launch_confirmation:
            print("Aborted.")
            return TaskWorkResult(
                task_id=task_id,
                agent_name=task_id,
                launch_state="declined",
            )

    with timer.stage("force_reuse_cleanup"):
        try:
            selection = revalidate_bead_work_launch_selection(
                selection,
                bead_assignees={task_id: issue.assignee},
            )
            if not selection.has_launches:
                agent_name = (
                    selection.preserved_names[0]
                    if selection.preserved_names
                    else task_id
                )
                print(
                    f"Task {task_id} is already assigned to live agent "
                    f"{agent_name}; no new agent was launched."
                )
                return TaskWorkResult(
                    task_id=task_id,
                    agent_name=agent_name,
                    launch_state="already_running",
                )
            query = prepare_selected_bead_work_force_reuse(
                query,
                selection=selection,
                bead_assignees={task_id: issue.assignee},
            )
        except ForcedReuseCleanupError as exc:
            raise TaskBeadWorkError(str(exc)) from exc

    try:
        preflight_bead_work_launch_names(
            selection.launch_names,
            resume_command=f"sase bead work {task_id}",
            timer=timer,
        )
    except ForcedReuseCleanupError as exc:
        raise TaskBeadWorkError(str(exc)) from exc

    prior_status = issue.status
    prior_assignee = issue.assignee
    try:
        # A contended preclaim never reaches the store, so an exhausted retry
        # budget leaves the task exactly as it was found — nothing to roll back.
        with timer.stage("preclaim"):
            retry_bead_store_mutation(
                lambda: proj.update(
                    task_id,
                    status=Status.IN_PROGRESS.value,
                    assignee=task_id,
                ),
                beads_dir=proj.beads_dir,
                what=f"preclaim task {task_id}",
                resume_command=f"sase bead work {task_id}",
            )
    except (BeadStoreContentionError, KeyError, ValueError) as exc:
        raise TaskBeadWorkError(str(exc)) from exc

    task_relocations: tuple[Any, ...] = ()
    try:
        with timer.stage("graph_publication"):
            checkpoint_result = checkpoint_task_work_launch(
                proj.beads_dir,
                task_id,
                no_push=no_push,
                timer=timer,
            )
            task_relocations = tuple(getattr(checkpoint_result, "bead_relocations", ()))
    except TaskLaunchCheckpointError as exc:
        rollback_task_work_launch(
            proj,
            task_id,
            prior_status=prior_status,
            prior_assignee=prior_assignee,
            no_push=no_push,
        )
        raise TaskBeadWorkError(str(exc)) from exc
    except Exception as exc:
        rollback_task_work_launch(
            proj,
            task_id,
            prior_status=prior_status,
            prior_assignee=prior_assignee,
            no_push=no_push,
        )
        raise TaskBeadWorkError(
            f"task launch checkpoint failed before agent launch for {task_id}: {exc}"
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
                "For broader diagnostics, run `sase doctor -v`."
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
                f"resume with: sase bead work {moved_task_id}"
            )

    try:
        with timer.stage("agent_launch"):
            results = launch_bead_work_agents(
                query,
                segment_extra_env=task_work_segment_env(task_id, size=issue.size),
                expected_names={task_id},
                launch_context=vcs_context,
            )
    except Exception as exc:
        launched_results = list(getattr(exc, "results", []))
        launched_pids = [result.pid for result in launched_results]
        rollback_task_work_launch(
            proj,
            task_id,
            prior_status=prior_status,
            prior_assignee=prior_assignee,
            no_push=no_push,
            launched_pids=launched_pids,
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

    if len(results) != 1:
        launched_pids = [result.pid for result in results]
        rollback_task_work_launch(
            proj,
            task_id,
            prior_status=prior_status,
            prior_assignee=prior_assignee,
            no_push=no_push,
            launched_pids=launched_pids,
            launched_results=results,
        )
        raise TaskBeadWorkError(
            f"agent launch failed for task {task_id}: expected exactly one task "
            f"agent, but launcher returned {len(results)} results"
        )

    workspace_num = results[0].workspace_num
    print(
        f"✓ Launched agent {task_id} for task {task_id} — {issue.title} "
        f"(workspace {workspace_num})"
    )
    return TaskWorkResult(
        task_id=task_id,
        agent_name=task_id,
        launch_state="launched",
        workspace_num=workspace_num,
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


__all__ = [
    "TaskBeadWorkError",
    "TaskLaunchState",
    "TaskWorkResult",
    "launch_task_bead_work",
]
