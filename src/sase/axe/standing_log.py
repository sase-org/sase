"""Everything that is shown about standing tasks, from one answer of the core.

The core knows the bead stores and the rules. This module adds what only this
machine knows: the last check, and the agents that still work on an open run.
Every surface asks here, so that no two of them can disagree.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cached_property
from pathlib import Path
from typing import Any, Literal

from sase.axe.standing_check import newest_check_is_undecided
from sase.axe.standing_inventory import (
    LastCheck,
    StandingEntry,
    StandingJobHere,
    job_of,
    last_check,
)
from sase.axe.standing_open_run import (
    NOTICE_AFTER,
    UNDECIDED_NOTICE_AFTER,
    OpenRun,
    open_runs,
)
from sase.axe.standing_store import HISTORY_RUNS
from sase.bead.model import Issue, Status
from sase.core import bead_read_facade
from sase.core.local_machine import local_machine_label
from sase.core.time import local_timezone_name

type LogMode = Literal["task", "all", "summary"]

#: Lists every run of any task one by one.
_EVERY_RUN = 1_000_000


@dataclass(frozen=True)
class StandingSource:
    """One standing task, and where to look for what this machine knows of it."""

    beads_dir: Path
    project: str
    """The directory key of the project."""

    project_name: str
    task: Issue
    job: StandingJobHere | None = None

    @cached_property
    def check(self) -> LastCheck | None:
        """The last check here, if any."""
        if self.job is None:
            return None
        return last_check(self.job.routine, self.job.instance, self.project)

    @cached_property
    def open_run(self) -> dict[str, Any] | None:
        """What the scheduler here knows about the run that has no verdict."""
        return _open_run_wire(self)


@dataclass(frozen=True)
class _StandingOverview:
    """What a list shows about one task."""

    summary: dict[str, Any] = field(default_factory=dict)
    """Its state, and what needs a person. Empty if there is an ``error``."""

    runs: dict[str, dict[str, Any]] = field(default_factory=dict)
    """Its newest runs by ID, with their agents."""

    error: str = ""
    """Why its store can't be read."""


def source_of(entry: StandingEntry) -> StandingSource | None:
    """Return the source for *entry*, or ``None`` if it has no task to read."""
    origin = entry.store.origin
    if entry.task is None or origin.beads_dir is None or entry.unavailable:
        return None
    return StandingSource(
        origin.beads_dir,
        origin.project_key,
        origin.project_label,
        entry.task,
        entry.job.here if entry.job else None,
    )


def standing_log(
    sources: Sequence[StandingSource],
    mode: LogMode,
    *,
    limit: int | None = None,
    before: str | None = None,
) -> dict[str, Any]:
    """Return the core's answer about *sources*, in their order.

    *limit* is the most ended runs to list one by one. With *before*, a run or a
    cursor of an earlier answer, only older runs are listed. Blocks on disk.
    """
    return bead_read_facade.standing_log(
        {
            "now": _now().isoformat(),
            "timezone": local_timezone_name() or "UTC",
            "mode": mode,
            "limit": limit,
            "before": before,
            "sources": [_wire(source) for source in sources],
        }
    )


def standing_overviews(
    sources: Sequence[StandingSource], runs: int = 0
) -> list[_StandingOverview]:
    """Return the state of each of *sources* and about its *runs* newest runs.

    All states come from one answer. Blocks on disk.
    """
    answer = standing_log(sources, "summary")
    errors = {
        (row["project"], row["task_id"]): row["error"] for row in answer["unavailable"]
    }
    tasks = iter(answer["tasks"])
    overviews = []
    for source in sources:
        if error := errors.get((source.project_name, source.task.id)):
            overviews.append(_StandingOverview(error=error))
            continue
        summary = next(tasks)
        asked = any(need["kind"] == "request" for need in summary["needs_you"])
        newest = {}
        if runs and (summary["results"] or asked):
            try:
                newest = _newest_runs(source, runs)
            except (KeyError, OSError, RuntimeError, ValueError) as exc:
                overviews.append(_StandingOverview(error=str(exc)))
                continue
        overviews.append(_StandingOverview(summary, newest))
    return overviews


def _newest_runs(source: StandingSource, count: int) -> dict[str, dict[str, Any]]:
    answer = standing_log([source], "task", limit=count)
    runs = _listed_runs(answer)
    if (cursor := answer["cursor"]) is not None and len(runs) < count:
        # The first page folds older runs. The next one lists them one by one.
        older = standing_log([source], "task", limit=count, before=cursor)
        runs += _listed_runs(older)
    return {run["run_id"]: run for run in runs}


def _listed_runs(answer: dict[str, Any]) -> list[dict[str, Any]]:
    """Return every run that *answer* lists one by one."""
    return [
        *answer["now"],
        *answer["unsolved"],
        *(
            entry
            for period in answer["periods"]
            for entry in period["entries"]
            if entry["type"] == "run"
        ),
    ]


def run_entry(source: StandingSource, run_id: str) -> dict[str, Any] | None:
    """Return what the log says about one run, with all its detail."""
    before = None
    while True:
        # Later pages list every run one by one, also those that fold at first.
        answer = standing_log([source], "task", limit=_EVERY_RUN, before=before)
        listed = _listed_runs(answer)
        if found := next((run for run in listed if run["run_id"] == run_id), None):
            return found
        if (before := answer["cursor"]) is None:
            return None


def source_of_task(
    project: str, project_name: str, beads_dir: Path, task: Issue
) -> StandingSource:
    """Return the source for a task that the caller has read already.

    Raises ``ValueError`` or ``OSError`` if the jobs here can't be read.
    """
    key = task.external_ref.removeprefix("standing:")
    return StandingSource(beads_dir, project, project_name, task, job_of(project, key))


# --- What this machine knows --------------------------------------------------------


def _wire(source: StandingSource) -> dict[str, Any]:
    check = source.check
    return {
        "beads_dir": str(source.beads_dir),
        "task_id": source.task.id,
        "project_key": source.project,
        "project_name": source.project_name,
        "per_day": source.job.per_day if source.job else None,
        "last_check": None if check is None else _check_wire(check),
        "open_run": source.open_run,
    }


def _check_wire(check: LastCheck) -> dict[str, Any]:
    return {
        "at": check.at,
        "machine": local_machine_label(),
        "answer": check.answer,
        "items": list(check.items),
        "reason": check.reason or None,
    }


def _open_run_wire(source: StandingSource) -> dict[str, Any] | None:
    """Return what the scheduler here knows about the run that has no verdict."""
    if source.job is None or source.task.status is Status.CLOSED:
        return None
    opened = [
        run
        for run in open_runs(source.job.routine, source.job.instance)
        if run.project == source.project and not run.observe
    ]
    if not opened:
        return None
    _, history = bead_read_facade.run_page(
        source.beads_dir, source.task.id, HISTORY_RUNS
    )
    for run in opened:
        if (bead := _bead_of(run, history)) is not None:
            return {"run_id": bead.id, **_progress(run, bead)}
    return None


def _bead_of(run: OpenRun, history: Sequence[Issue]) -> Issue | None:
    """Return the bead of *run*. Each time a review sends it back, it has a new one."""
    if not run.review:
        return next(
            (bead for bead in history if bead.external_ref == run.external_ref), None
        )
    since = datetime.fromisoformat(run.started_at).replace(microsecond=0)
    return next(
        (
            bead
            for bead in history
            if bead.task_type != "run"
            and datetime.fromisoformat(bead.created_at) >= since
        ),
        None,
    )


def _progress(run: OpenRun, bead: Issue) -> dict[str, Any]:
    """Say how far *run* is, and who works on it."""
    facts: dict[str, Any] = {
        "items": run.items,
        "evidence": "\n".join(str(item.get("evidence", "")) for item in run.findings)
        if len(run.findings) == 1
        else None,
        "question": run.last_question or None,
    }
    ended_at = bead.closed_at if run.review else run.ended_at
    if ended_at:
        undecided = newest_check_is_undecided(run.routine, run.job)
        after = UNDECIDED_NOTICE_AFTER if undecided else NOTICE_AFTER
        return {
            **facts,
            "phase": "checking",
            "notice_at": _later(ended_at, after),
        }
    return {**facts, **_agents(run, bead)}


def _agents(run: OpenRun, bead: Issue) -> dict[str, Any]:
    """Return who works on *run* now, or what its agents wait for."""
    from sase.axe.standing_agents import look_at_agents, queued_launches

    launch, since = run.run_id, run.started_at
    if run.review:
        launch, since = bead.id, datetime.fromisoformat(bead.created_at).isoformat()
    try:
        look = look_at_agents(run.project, launch, since)
        if look.gap:
            # Nothing is known for sure, so the store's own facts decide.
            return {}
        waits = look.waits
        if not look.started and not run.seen_started:
            waits = waits or queued_launches(run.project, bead.id)
    except (KeyError, OSError, RuntimeError, ValueError):
        return {}
    live = [
        {
            "agent": agent.name,
            "model": agent.final.meta.get("model"),
            "started_at": next(
                filter(None, (turn.meta.get("run_started_at") for turn in agent.turns)),
                None,
            ),
        }
        for agent in look.agents
        if agent.working
    ]
    if look.started or run.seen_started:
        if run.review:
            # Once its agent is done, a person goes on with it.
            return {"agents": live}
        return {"agents": live, "phase": "running" if look.working else "checking"}
    over = bool(look.agents) and not look.working and not waits
    if run.review:
        # Nobody hears about its queue, and a person may have to start it first.
        waiting = bool(live or waits)
        return (
            {"agents": live, "phase": "waiting", "waits_for": list(waits)}
            if waiting
            else {}
        )
    if over:
        return {"phase": "checking"}
    return {
        "agents": live,
        "phase": "waiting",
        "waits_for": list(waits),
        "notice_at": _later(run.started_at, NOTICE_AFTER),
    }


def _later(moment: str, after: timedelta) -> str:
    return (datetime.fromisoformat(moment) + after).isoformat()


def _now() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "LogMode",
    "StandingSource",
    "run_entry",
    "source_of",
    "source_of_task",
    "standing_log",
    "standing_overviews",
]
