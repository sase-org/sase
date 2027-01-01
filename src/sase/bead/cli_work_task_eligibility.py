"""Decide whether a task bead may get an agent, for every way to start one.

``sase bead work <task-id>`` and ``sase bead work <tale>`` ask the same questions
here, so they give the same answers and exit codes.
"""

from __future__ import annotations

from pathlib import Path

from sase.bead._cli_work_task_types import TaskBeadWorkError, not_started
from sase.bead.launch_refusal import LaunchRefusal
from sase.bead.model import Issue, Status
from sase.bead.standing import scheduler_managed


def require_launchable_task(issue: Issue, beads_dir: Path | str) -> dict[str, str]:
    """Raise unless an agent may start on the task *issue*; return its close events.

    The caller has checked that *issue* is a task and no requested run. The close
    events go to the new agent's environment, so a cancel from here on stops it.

    Raises :class:`TaskBeadWorkError`, or ``TaskLaunchBlocked`` for open blockers.
    """
    if scheduler_managed(issue):
        named = issue.works_on.bead_id if issue.works_on else issue.id
        raise TaskBeadWorkError(
            f"{issue.id} is managed by the scheduler. "
            f"Use `sase standing start {named}`.",
            refusal=not_started("the scheduler starts this bead"),
        )
    if issue.status not in {Status.OPEN, Status.READY, Status.IN_PROGRESS}:
        raise TaskBeadWorkError(
            f"task {issue.id} cannot be launched from status={issue.status.value}; "
            "expected open, ready, or recoverable in_progress",
            refusal=not_started("the bead was no longer open"),
        )

    from sase.agent.launch_bead import launch_close_events
    from sase.bead.changes.origin import resolve_bead_event_origin
    from sase.bead.task_launch import TaskLaunchBlocked
    from sase.core.bead_read_facade import active_blocker_ids

    # Read before anything slow, so a cancel from here on stops the launch.
    close_events = launch_close_events(
        beads_dir,
        [issue.id],
        deliberate=resolve_bead_event_origin() == "human",
    )
    blockers = active_blocker_ids(beads_dir, issue.id)
    if blockers:
        blocked = TaskLaunchBlocked(issue.id, blockers)
        blocked.refusal = LaunchRefusal("blocked", f"waiting on {blockers[0]}")
        raise blocked
    return close_events


__all__ = ["require_launchable_task"]
