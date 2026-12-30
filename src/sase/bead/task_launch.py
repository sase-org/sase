"""Shared host-side launch helpers for standalone task beads."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from sase.bead.epic_launch import (
    EpicLaunchOrigin,
    epic_launch_origin_from_gate_source,
    resolve_epic_launch_project,
)

if TYPE_CHECKING:
    from sase.bead.launch_refusal import LaunchRefusal
    from sase.notification_gates.models import GateError
    from sase.procs.models import Proc


_TASK_LAUNCH_TAGS = ("task", "launch")
_TASK_LAUNCH_SUBMIT_LOCK = "task-launch-submit"
_TASK_LAUNCH_LEASE_WORKFLOW = "task-launch"

type TaskLaunchOrigin = EpicLaunchOrigin


class TaskLaunchBlocked(RuntimeError):
    """A task bead cannot launch because it has open dependencies.

    ``refusal`` is set only by a launcher that knows it started no agent.
    """

    refusal: LaunchRefusal | None = None

    def __init__(self, bead_id: str, blocker_ids: Sequence[str]) -> None:
        self.bead_id = bead_id
        self.blocker_ids = tuple(blocker_ids)
        super().__init__(_task_launch_blocked_message(bead_id, blocker_ids))


class _RunRequestHeld(TaskLaunchBlocked):
    """A run that was asked for cannot start now, and keeps waiting."""

    def __init__(self, bead_id: str, reason: str) -> None:
        super().__init__(bead_id, ())
        self.args = (f"{bead_id} keeps waiting: {reason}",)


def _task_launch_blocked_message(bead_id: str, blocker_ids: Sequence[str]) -> str:
    """Return the teaching message used by every blocked-task launch surface."""
    ids = ", ".join(blocker_ids)
    return (
        f"{bead_id} waits on {ids}: close them first, or remove the "
        "dependency with sase bead dep rm"
    )


def task_launch_blocked_gate_error(exc: TaskLaunchBlocked) -> GateError:
    """Convert a blocked launch into the gate-action error callers surface."""
    from sase.notification_gates.models import GateError

    return GateError("task_launch_blocked", exc.bead_id, str(exc))


def _task_launch_blockers(project: str, bead_id: str) -> list[str]:
    """Return active blocker IDs for *bead_id* in *project*'s bead store."""
    from sase.bead.store_locator import canonical_beads_dir_for_project
    from sase.core.bead_read_facade import active_blocker_ids

    beads_dir = canonical_beads_dir_for_project(project)
    if beads_dir is None:
        raise FileNotFoundError(f"bead store is missing for project {project}")
    return list(active_blocker_ids(beads_dir, bead_id))


def _run_request_hold(project: str, bead_id: str) -> str | None:
    """Return why a requested run cannot start now. Other beads have no such hold."""
    from sase.bead.standing import is_run_request, request_hold
    from sase.bead.store_locator import canonical_beads_dir_for_project
    from sase.core.bead_read_facade import show

    beads_dir = canonical_beads_dir_for_project(project)
    if beads_dir is None:
        return None
    issue = show(beads_dir, bead_id)
    return request_hold(beads_dir, issue) if is_run_request(issue) else None


def task_launch_origin_from_gate_source(
    source: str | None,
) -> TaskLaunchOrigin:
    """Map a neutral gate response source to its task-launch origin."""
    return epic_launch_origin_from_gate_source(source)


def _build_task_launch_argv(
    task_id: str,
    *,
    feedback: str | None = None,
    yes_to_all: bool = True,
) -> list[str]:
    """Build the canonical standalone task-bead launch command."""
    confirmation_flag = "--yes-to-all" if yes_to_all else "--yes"
    argv = ["sase", "bead", "work", task_id, confirmation_flag]
    feedback_text = feedback.strip() if feedback else ""
    if feedback_text:
        argv.extend(["--launch-feedback", feedback_text])
    return argv


def _resolve_task_launch_cwd(
    project_dir: str | Path | None,
    *,
    agent_project_file: str | Path | None = None,
) -> Path:
    """Resolve a task bead's canonical project to its primary checkout.

    Used only by foreground gate-answer mutations, such as task-triage or
    snooze responses, that apply a user's explicit decision and commit with
    the default user mutation origin. Task-bead *launches* no longer use this
    -- they resolve project identity and acquire an operational lease instead.
    """
    project = resolve_epic_launch_project(
        project_dir,
        agent_project_file=agent_project_file,
    )
    from sase.running_field import get_workspace_directory

    primary = Path(get_workspace_directory(project, 1)).expanduser()
    if not primary.is_dir():
        raise FileNotFoundError(f"primary workspace is missing: {primary}")
    return primary


def resolve_task_launch_cwd_for_project(project: str) -> Path:
    """Resolve an explicit SASE project key to its primary checkout."""
    from sase.ace.patch.project_spec_path import preferred_project_spec_path
    from sase.core.paths import is_valid_sase_project_name, sase_projects_dir

    if not is_valid_sase_project_name(project):
        raise ValueError(f"invalid SASE project key: {project}")
    project_dir = sase_projects_dir() / project
    project_file = Path(preferred_project_spec_path(str(project_dir), project))
    if not project_file.is_file():
        raise FileNotFoundError(f"project file is missing for {project}")
    return _resolve_task_launch_cwd(None, agent_project_file=project_file)


def submit_task_launch_task(
    task_id: str,
    *,
    project: str,
    feedback: str | None = None,
    origin: TaskLaunchOrigin = "api",
    before_submit: Callable[[str], None] | None = None,
) -> Proc:
    """Submit or reuse one task-bead launch through a leased checkout.

    *before_submit* runs once the lease is ready, immediately before the
    submit, with the ID the new proc will carry. If it raises, the lease is
    released and nothing is submitted. It does not run when an active launch
    is reused.
    """
    from sase.logs._bounded import log_file_lock
    from sase.procs import procs_dir
    from sase.procs.ids import new_proc_id
    from sase.procs.request import ProcSubmitRequest
    from sase.workspace_provider.lease import (
        acquire_operational_lease,
        release_operational_lease,
        submit_via_lease,
    )

    with log_file_lock(procs_dir() / _TASK_LAUNCH_SUBMIT_LOCK):
        if existing := _active_task_launch(task_id):
            return existing
        blockers = _task_launch_blockers(project, task_id)
        if blockers:
            raise TaskLaunchBlocked(task_id, blockers)
        if held := _run_request_hold(project, task_id):
            raise _RunRequestHeld(task_id, held)
        lease = acquire_operational_lease(
            project,
            workflow=_TASK_LAUNCH_LEASE_WORKFLOW,
            holder=f"task-launch:{task_id}",
        )
        proc_id: str | None = None
        if before_submit is not None:
            proc_id = new_proc_id()
            try:
                before_submit(proc_id)
            except BaseException:
                release_operational_lease(lease)
                raise
        return submit_via_lease(
            ProcSubmitRequest(
                argv=_build_task_launch_argv(task_id, feedback=feedback),
                label=f"Task launch · {task_id}",
                cwd=str(lease.checkout_dir),
                origin=origin,
                proc_id=proc_id,
                project=project,
                session_id=None,
                tags=_TASK_LAUNCH_TAGS,
            ),
            lease,
        )


def submit_task_launch_for_project(
    project: str,
    bead_id: str,
    *,
    feedback: str | None = None,
    origin: TaskLaunchOrigin | None = None,
    before_submit: Callable[[str], None] | None = None,
) -> Proc:
    """Submit or reuse *project*'s task launch through a leased checkout.

    See :func:`submit_task_launch_task` for *before_submit*.
    """
    return submit_task_launch_task(
        bead_id,
        project=project,
        feedback=feedback,
        origin=origin or "api",
        before_submit=before_submit,
    )


def _is_task_launch_row(task: Proc) -> bool:
    """Return whether *task* is a task-bead launch row."""
    return set(_TASK_LAUNCH_TAGS).issubset(task.tags) and (
        len(task.command) >= 4 and task.command[:3] == ["sase", "bead", "work"]
    )


def is_task_launch_proc(
    task: Proc,
    *,
    project: str | None = None,
    bead_id: str | None = None,
) -> bool:
    """Return whether *task* is a task-bead launch matching optional identity."""
    if not _is_task_launch_row(task):
        return False
    if project is not None and task.project != project:
        return False
    if bead_id is not None and task.command[3] != bead_id:
        return False
    return True


def active_task_launch_bead_ids() -> frozenset[str]:
    """Return bead IDs with an active task-bead launch."""
    from sase.procs import (
        ACTIVE_PROC_STATUSES,
        COMMAND_PROC_KIND,
        DETACHED_PROC_KIND,
        read_procs,
    )

    return frozenset(
        task.command[3]
        for task in read_procs(
            status=ACTIVE_PROC_STATUSES,
            kind={COMMAND_PROC_KIND, DETACHED_PROC_KIND},
        )
        if _is_task_launch_row(task)
    )


def _active_task_launch(task_id: str) -> Proc | None:
    """Return the newest active launch for *task_id*, if any."""
    from sase.procs import (
        ACTIVE_PROC_STATUSES,
        COMMAND_PROC_KIND,
        DETACHED_PROC_KIND,
        read_procs,
    )

    for task in read_procs(
        status=ACTIVE_PROC_STATUSES,
        kind={COMMAND_PROC_KIND, DETACHED_PROC_KIND},
    ):
        if is_task_launch_proc(task, bead_id=task_id):
            return task
    return None


__all__ = [
    "TaskLaunchBlocked",
    "TaskLaunchOrigin",
    "active_task_launch_bead_ids",
    "is_task_launch_proc",
    "resolve_task_launch_cwd_for_project",
    "submit_task_launch_for_project",
    "submit_task_launch_task",
    "task_launch_blocked_gate_error",
    "task_launch_origin_from_gate_source",
]
