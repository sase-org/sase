"""Shared presentation of standing tasks and their linked runs."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from sase.bead.model import Issue, Status

_ACTIVE = (Status.OPEN, Status.CLAIMED, Status.IN_PROGRESS, Status.SNOOZED)


#: Glyph and Rich style of every state a standing task can be shown in.
STANDING_STATE_STYLES = {
    "paused": ("‖", "bold yellow"),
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
    active_id: str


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
        active_id = next((r.id for r in live if is_run_on(r, task.id)), "")
        if active_id:
            return StandingActivity(total, tuple(runs), "running", active_id)
    active_id = next((r.id for r in runs if run_is_active(r)), "")
    return StandingActivity(total, tuple(runs), state, active_id)
