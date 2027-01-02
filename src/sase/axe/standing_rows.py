"""The list of standing tasks that ``sase standing`` shows, what needs you first."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sase.axe.standing_inventory import LastCheck, StandingEntry, standing_entries
from sase.axe.standing_log import StandingSource, source_of, standing_log

#: The order of the tasks that need nobody, and of those that do.
_PRIORITY = (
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


@dataclass(frozen=True)
class StandingRow:
    """One standing task, or a job that has none."""

    project: str
    key: str
    job: str | None
    id: str | None
    title: str | None
    state: str
    """The core's state, or ``missing`` or ``unavailable``, which only the host sees."""

    reason: str
    last_check: LastCheck | None
    since: str | None = None
    """Since when a run is open or the task is paused."""

    until: str | None = None
    """When the first set-aside item comes back."""

    run_id: str | None = None
    """The open run."""

    set_aside: list[dict[str, Any]] = field(default_factory=list)
    results: list[dict[str, Any]] = field(default_factory=list)
    """The last ten results, oldest first."""

    totals: dict[str, int] | None = None
    today: dict[str, Any] | None = None
    needs_you: list[dict[str, Any]] = field(default_factory=list)
    """What only a person can do, each with its reason and a command."""


def standing_rows() -> list[StandingRow]:
    """Return every standing task and every job without one. Blocks on disk."""
    entries = standing_entries()
    sources = [source_of(entry) for entry in entries]
    known = [source for source in sources if source is not None]
    answer = standing_log(known, "summary")
    errors = {
        (row["project"], row["task_id"]): row["error"] for row in answer["unavailable"]
    }
    tasks = iter(answer["tasks"])
    rows = []
    for entry, source in zip(entries, sources, strict=True):
        if source is None:
            rows.append(_host_row(entry))
        elif error := errors.get((source.project_name, source.task.id)):
            rows.append(_row(entry, source, state="unavailable", reason=error))
        else:
            rows.append(_task_row(entry, source, next(tasks)))
    return sorted(
        rows,
        key=lambda row: (
            not row.needs_you and row.state != "unavailable",
            _PRIORITY.index(row.state),
            row.project,
            row.key,
        ),
    )


def _task_row(
    entry: StandingEntry, source: StandingSource, task: dict[str, Any]
) -> StandingRow:
    return _row(
        entry,
        source,
        state=task["state"],
        reason=task["reason"] or "",
        since=task["since"],
        until=task["until"],
        run_id=task["run_id"],
        set_aside=task["set_aside"],
        results=task["results"],
        totals=task["totals"],
        today=task["today"],
        needs_you=task["needs_you"],
    )


def _row(
    entry: StandingEntry, source: StandingSource, *, state: str, **facts: Any
) -> StandingRow:
    return StandingRow(
        project=source.project_name,
        key=entry.key,
        job=entry.job.label if entry.job else None,
        id=source.task.id,
        title=source.task.title,
        state=state,
        last_check=source.check,
        **facts,
    )


def _host_row(entry: StandingEntry) -> StandingRow:
    """Return the row of a job without a task, or of a store that can't be read."""
    project = entry.store.origin.project_label
    label = entry.job.label if entry.job else None
    needs = []
    reason = entry.unavailable
    if not entry.unavailable:
        reason = "This job has no standing task yet, so it starts no agents"
        needs.append(
            {
                "kind": "missing",
                "reason": reason,
                "command": f"sase standing new {label} -P {project}",
                "run_id": None,
            }
        )
    return StandingRow(
        project=project,
        key=entry.key,
        job=label,
        id=None,
        title=None,
        state="unavailable" if entry.unavailable else "missing",
        reason=reason,
        last_check=entry.job.last_check() if entry.job else None,
        needs_you=needs,
    )


__all__ = ["StandingRow", "standing_rows"]
