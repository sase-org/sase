"""Standing tasks and their folded runs in the Beads pane.

Grouping runs in the snapshot worker and rendering them here never reads a store.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from rich.text import Text

from sase.bead.model import Issue
from sase.bead.run_presentation import run_view
from sase.bead.runs import bead_runs
from sase.bead.standing import (
    SHOWN_RUNS,
    STANDING_STATE_STYLES,
    run_is_active,
    standing_state,
)

from .beads_data_models import BeadsSnapshot, ProjectBead, StandingRuns

if TYPE_CHECKING:
    from sase.axe.standing_detail import StandingDetail


def group_standing_runs(
    tasks: Iterable[ProjectBead],
) -> dict[tuple[str, str], StandingRuns]:
    """Return every standing task's runs, newest first, keyed by project and ID."""
    tasks = tuple(tasks)
    named: dict[tuple[str, str], list[Issue]] = {
        (item.project, item.issue.id): []
        for item in tasks
        if item.issue.task_type == "standing"
    }
    standing = [item for item in tasks if (item.project, item.issue.id) in named]
    for item in tasks:
        if (works_on := item.issue.works_on) is not None:
            if (runs := named.get((item.project, works_on.bead_id))) is not None:
                runs.append(item.issue)
    groups = {}
    for item in standing:
        key = (item.project, item.issue.id)
        ordered = bead_runs(item.issue.id, named[key])
        groups[key] = StandingRuns(standing_state(item.issue, ordered), ordered)
    return groups


def standing_parent(
    snapshot: BeadsSnapshot, project: str, issue: Issue
) -> tuple[str, str] | None:
    """Return the key of the standing task that *issue* is folded under."""
    if issue.works_on is None:
        return None
    key = (project, issue.works_on.bead_id)
    return key if key in snapshot.standing else None


def standing_fold_key(
    snapshot: BeadsSnapshot, project: str, issue: Issue
) -> tuple[str, str] | None:
    """Return the fold that a standing task or one of its runs belongs to."""
    key = (project, issue.id)
    if key in snapshot.standing:
        return key
    return standing_parent(snapshot, project, issue)


def top_level_tasks(snapshot: BeadsSnapshot) -> tuple[ProjectBead, ...]:
    """Return the tasks that have a row of their own when every fold is closed."""
    if not snapshot.standing:
        return snapshot.tasks
    return tuple(
        item
        for item in snapshot.tasks
        if standing_parent(snapshot, item.project, item.issue) is None
    )


def shown_runs(runs: tuple[Issue, ...]) -> tuple[Issue, ...]:
    """Return the newest runs, plus an active one that newer requests pushed out."""
    return (
        *runs[:SHOWN_RUNS],
        *(run for run in runs[SHOWN_RUNS:] if run_is_active(run)),
    )


def standing_state_property(
    task: Issue, group: StandingRuns, detail: StandingDetail | None
) -> Text:
    """Render the state with what explains it: the pause reason or the live run."""
    state = group.state
    if state in {"open", "running"} and detail is not None:
        # Only this machine can tell true from unknown, and a run whose agents
        # work from one that waits for them.
        state = detail.state
    glyph, style = STANDING_STATE_STYLES[state]
    text = Text(f"{glyph} {state}", style=style)
    if state == "paused":
        why = task.task_type_fields.get("paused_reason", "").strip()
    else:
        why = next((run.id for run in group.runs if run_is_active(run)), "")
    if why and state in {"paused", "running", "waiting"}:
        text.append(f" · {why}", style="white")
    return text


def run_row_text(run: Issue, *, triage: bool) -> Text:
    """Render one run with the marks that ``sase bead show`` gives it."""
    row = run_view(run)
    text = Text("    ", no_wrap=True, overflow="ellipsis")
    text.append(f"{row.glyph} ", style=row.rich_color)
    if triage:
        text.append("✦ ", style="bold #D787FF")
    text.append(f"{row.run_id} ", style="bold #FFD700")
    text.append(f" {row.state}", style=row.rich_color)
    text.append(f"  {row.headline}", style="white")
    return text


__all__ = [
    "group_standing_runs",
    "run_row_text",
    "shown_runs",
    "standing_fold_key",
    "standing_parent",
    "standing_state_property",
    "top_level_tasks",
]
