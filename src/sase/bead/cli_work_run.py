"""Start a requested run of a standing task for ``sase bead work``.

The request keeps its bead: the scheduler's launch path promotes it to the run.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sase.bead.changes.origin import resolve_bead_event_origin
from sase.bead.cli_work_plan import confirm_launch
from sase.bead.model import Issue

if TYPE_CHECKING:
    from sase.bead.cli_work_task import TaskWorkResult


def launch_requested_run(issue: Issue, *, dry_run: bool, yes: bool) -> TaskWorkResult:
    """Check again and launch the run that a person has approved."""
    from sase.axe.standing_start import start_request
    from sase.bead.cli_work_task import TaskBeadWorkError, TaskWorkResult

    if resolve_bead_event_origin() == "agent":
        raise TaskBeadWorkError(
            f"{issue.id} waits for a person, so an agent cannot start it"
        )
    print(f"Run requested on a standing task: {issue.id} · {issue.title}")
    if dry_run:
        print("A real launch checks the task again and starts the job's agents.")
        return TaskWorkResult(issue.id, "", "dry_run")
    if not yes:
        confirmed = confirm_launch()
        if confirmed is None:
            raise TaskBeadWorkError(
                "refusing agent launch with non-interactive stdin; re-run with --yes"
            )
        if not confirmed:
            print("Aborted.")
            return TaskWorkResult(issue.id, "", "declined")
    try:
        result = start_request(issue)
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        raise TaskBeadWorkError(f"{issue.id} keeps waiting: {exc}") from exc
    if result.state == "held":
        raise TaskBeadWorkError(f"{issue.id} keeps waiting: {result.message}")
    if result.state == "failed":
        raise TaskBeadWorkError(f"{issue.id} started no agent: {result.message}")
    if result.state == "already_true":
        print(f"✓ Closed {issue.id}: the statement is true now, so no agent started")
        return TaskWorkResult(issue.id, "", "already_true")
    if result.state == "in_review":
        print(f"✓ Closed {issue.id}: you review its run in {result.message}")
        return TaskWorkResult(issue.id, "", "in_review")
    print(f"✓ Started {issue.id} · {', '.join(result.agents) or 'agents are queued'}")
    if result.message:
        print(f"Not every agent started: {result.message}")
    return TaskWorkResult(issue.id, next(iter(result.agents), ""), "launched")


__all__ = ["launch_requested_run"]
