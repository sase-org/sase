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
    "set_aside": ("⊘", "bold yellow"),
    "in_review": ("◈", "bold yellow"),
    "checking": ("◔", "cyan"),
    "waiting": ("◌", "yellow"),
    "running": ("●", "green"),
    "open": ("○", "cyan"),
    "not_due": ("○", "dim"),
    "true": ("✓", "green"),
    "closed": ("×", "dim"),
    "missing": ("?", "yellow"),
    "error": ("!", "bold red"),
    "unavailable": ("!", "red"),
}


#: The order of the states in a list, below the tasks that need a person.
_STATE_ORDER = (
    "paused",
    "error",
    "unavailable",
    "missing",
    "set_aside",
    "in_review",
    "checking",
    "waiting",
    "running",
    "open",
    "true",
    "closed",
)


def standing_order(state: str, *, needs_you: bool) -> tuple[bool, int]:
    """Return the sort key that puts what needs a person first."""
    return (not needs_you and state != "unavailable", _STATE_ORDER.index(state))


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
    """Return what a task does, for a view that holds only beads in memory.

    The core's log says more. This is its rule for a store without a host.
    """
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
    """The newest runs."""

    state: str
    """The core's state, without what only the machine with the job knows."""


def standing_activity(beads_dir: Path, task: Issue) -> StandingActivity:
    """Return the state of *task* and its newest runs, from its store alone."""
    from sase.axe.standing_log import StandingSource, standing_log
    from sase.core.bead_read_facade import run_page

    total, runs = run_page(beads_dir, task.id, SHOWN_RUNS)
    answer = standing_log([StandingSource(beads_dir, "", "", task)], "summary")
    # A store that changed in between can lack the task.
    state = next((row["state"] for row in answer["tasks"]), "unavailable")
    return StandingActivity(total, tuple(runs), state)
