"""Everything a detail view says about one standing task. Blocks on disk."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sase.axe._config_types import ChopConfig, StandingRunsConfig
from sase.axe.config import load_axe_config
from sase.axe.standing_inventory import (
    LastCheck,
    check_label,
    checked_state,
    last_scheduled_check,
    waiting_reason,
)
from sase.axe.standing_store import HISTORY_RUNS, decide_start
from sase.bead.cross_project import AmbiguousBeadProjectError, origin_for_project_ref
from sase.bead.model import Issue
from sase.bead.standing import SHOWN_RUNS, run_is_active, standing_state
from sase.core.bead_read_facade import run_page


@dataclass(frozen=True)
class StandingDetail:
    """One standing task, its newest runs, and what this machine knows about it."""

    state: str
    total: int
    runs: tuple[Issue, ...]
    facts: tuple[tuple[str, str], ...]
    """Labeled lines: what a run waits for, the last check, today's count, and
    the set-aside items."""


def load_standing_detail(project: str, beads_dir: Path, task: Issue) -> StandingDetail:
    """Read *task*'s runs, then its job and last check on this machine."""
    total, runs = run_page(beads_dir, task.id, HISTORY_RUNS)
    check: LastCheck | None = None
    limit: int | None = None
    state = standing_state(task, runs)
    waits = ""
    try:
        found = _job(project, task.external_ref.removeprefix("standing:"))
        if found is None:
            checked = "No job configured on this machine"
        else:
            routine, job = found
            limit = job.runs.per_day
            check = last_scheduled_check(routine, job.name)
            checked = check_label(check)
            if state == "running":
                active = next(filter(run_is_active, runs), None)
                waits = waiting_reason(active, routine, job.name)
    except (OSError, RuntimeError, ValueError) as exc:
        checked = f"Unavailable: {str(exc).splitlines()[0]}"
    facts = [("Last check", checked)]
    if waits:
        state = "waiting"
        facts.insert(0, ("Waiting", waits))
    try:
        decision = decide_start(
            task, runs, project=project, policy=StandingRunsConfig(), findings=None
        )
    except (RuntimeError, ValueError):
        # An unreadable timestamp or time zone hides the counts, not the task.
        decision = None
    if decision is not None:
        started, set_aside = decision["started_today"], decision["set_aside"]
        of_limit = f"{started} of {limit}" if limit is not None else str(started)
        facts.append(
            ("Today", f"{of_limit} run{'' if (limit or started) == 1 else 's'}")
        )
        if set_aside:
            facts.append(("Set aside", "\n".join(set_aside)))
    return StandingDetail(
        checked_state(state, check),
        total,
        tuple(runs[:SHOWN_RUNS]),
        tuple(facts),
    )


def _job(project: str, key: str) -> tuple[str, ChopConfig] | None:
    for routine in load_axe_config().lumberjacks.values():
        for job in routine.chops:
            if job.enabled and job.standing == key and _targets(job, project):
                return routine.name, job
    return None


def _targets(job: ChopConfig, project: str) -> bool:
    target = str(job.target.get("project", ""))
    if not target or target == project:
        return bool(target)
    try:
        origin = origin_for_project_ref(target)
    except AmbiguousBeadProjectError:
        return False
    return origin is not None and origin.project_key == project


__all__ = ["StandingDetail", "load_standing_detail"]
