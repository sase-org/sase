"""Shared presentation of standing tasks and their linked runs."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from sase.bead.model import Issue, IssueType, Status

_ACTIVE = (Status.OPEN, Status.CLAIMED, Status.IN_PROGRESS, Status.SNOOZED)


#: Glyph and Rich style of every state a standing task can be shown in.
STANDING_STATE_STYLES = {
    "paused": ("‖", "bold yellow"),
    "waiting": ("◌", "yellow"),
    "running": ("●", "green"),
    "open": ("○", "cyan"),
    "true": ("✓", "green"),
    "closed": ("×", "dim"),
    "missing": ("?", "yellow"),
    "error": ("!", "bold red"),
    "unavailable": ("!", "red"),
}


#: How many runs a history shows before it only counts the rest.
SHOWN_RUNS = 20


def scheduler_managed(issue: Issue) -> bool:
    """These task types have no ordinary task worker or claim to recover."""
    return issue.task_type in {"standing", "run"}


def is_run_request(issue: Issue) -> bool:
    """Return whether *issue* is a run that waits for a person to approve it."""
    return issue.task_type == "run" and issue.status is Status.READY


def pause_hold(task: Issue) -> str | None:
    """Return why nobody may ask for a run on *task* now, or ``None``."""
    if task.status is Status.CLOSED:
        return f"standing task {task.id} is closed"
    if task.task_type_fields.get("paused_at", "").strip():
        return f"{task.id} is paused. Resume it with sase standing resume {task.id}"
    return None


def start_hold(beads_dir: Path, task: Issue) -> str | None:
    """Return why no run may start on *task* now, or ``None``.

    Only for telling people early. The core decides again when a run starts.
    """
    if held := pause_hold(task):
        return held
    from sase.bead.runs import is_run_on
    from sase.core.bead_read_facade import list_issue_page

    _, live = list_issue_page(beads_dir, statuses=_ACTIVE, issue_types=[IssueType.TASK])
    active = next((run.id for run in live if is_run_on(run, task.id)), None)
    return f"{active} is still open on {task.id}" if active else None


def request_hold(beads_dir: Path, request: Issue) -> str | None:
    """Return why the run that was asked for in *request* may not start now."""
    from sase.core.bead_read_facade import show

    if request.works_on is None:
        return f"{request.id} names no standing task"
    return start_hold(beads_dir, show(beads_dir, request.works_on.bead_id))


def request_description(request: Issue) -> str:
    """Say why the run is wanted and what the check said, for whoever decides."""
    fields = request.task_type_fields
    items = [item for item in fields.get("item", "").split("\n") if item.strip()]
    evidence = fields.get("evidence", "").strip()
    if len(items) == 1:
        evidence = f"{items[0]}: {evidence}"
    found = "\n".join(f"- {line}" for line in evidence.split("\n") if line.strip())
    task = request.works_on.bead_id if request.works_on else ""
    return (
        f"Start a run on standing task `{task}` now.\n\n"
        f"**Why:** {request.creation_reason or '(no reason given)'}\n\n"
        f"**The check said:**\n\n{found or '- (nothing)'}"
    )


def run_is_active(run: Issue) -> bool:
    """Return whether *run* has started and not ended. A request has not."""
    return run.status in _ACTIVE


def standing_state(task: Issue, runs: Iterable[Issue]) -> str:
    """Display a live run as activity even when it holds a dependency."""
    if task.status is Status.CLOSED:
        return "closed"
    if task.task_type_fields.get("paused_at", "").strip():
        return "paused"
    if any(map(run_is_active, runs)):
        return "running"
    return "open"


@dataclass(frozen=True)
class StandingActivity:
    total: int
    runs: tuple[Issue, ...]
    state: str
    active: Issue | None
    """The run that has started and not ended."""


def standing_activity(beads_dir: Path, task: Issue) -> StandingActivity:
    """Keep the history page bounded even when a live run predates it."""
    from sase.bead.runs import is_run_on
    from sase.core.bead_read_facade import list_issue_page, run_page

    total, runs = run_page(beads_dir, task.id)
    state = standing_state(task, runs)
    if state == "open" and total > len(runs):
        # Newer ready requests can push a live run off the first page. Look
        # only at live run beads, never fetch the rest of the closed history.
        _, live = list_issue_page(beads_dir, statuses=_ACTIVE, task_types=["run"])
        active = next((r for r in live if is_run_on(r, task.id)), None)
        if active is not None:
            return StandingActivity(total, tuple(runs), "running", active)
    active = next(filter(run_is_active, runs), None)
    return StandingActivity(total, tuple(runs), state, active)
