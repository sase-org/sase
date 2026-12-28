"""Everything a detail view says about one standing task. Blocks on disk."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sase.axe._config_types import ChopConfig
from sase.axe.config import load_axe_config
from sase.axe.standing_inventory import (
    LastCheck,
    check_label,
    checked_state,
    last_scheduled_check,
)
from sase.bead.cross_project import AmbiguousBeadProjectError, origin_for_project_ref
from sase.bead.model import Issue, Status
from sase.bead.standing import SHOWN_RUNS, standing_state
from sase.core.axe_chop_facade import decide_standing_start
from sase.core.bead_read_facade import run_page
from sase.core.time import local_timezone_name

#: Covers the seven days an item stays set aside at far more than twelve runs a day.
_HISTORY_RUNS = 500


@dataclass(frozen=True)
class StandingDetail:
    """One standing task, its newest runs, and what this machine knows about it."""

    state: str
    total: int
    runs: tuple[Issue, ...]
    facts: tuple[tuple[str, str], ...]
    """Labeled lines: the last check, today's count, and the set-aside items."""


def load_standing_detail(project: str, beads_dir: Path, task: Issue) -> StandingDetail:
    """Read *task*'s runs, then its job and last check on this machine."""
    total, runs = run_page(beads_dir, task.id, _HISTORY_RUNS)
    check: LastCheck | None = None
    limit: int | None = None
    try:
        found = _job(project, task.external_ref.removeprefix("standing:"))
        if found is None:
            checked = "No job configured on this machine"
        else:
            routine, job = found
            limit = job.runs_per_day
            check = last_scheduled_check(routine, job.name)
            checked = check_label(check)
    except (OSError, RuntimeError, ValueError) as exc:
        checked = f"Unavailable: {str(exc).splitlines()[0]}"
    facts = [("Last check", checked)]
    try:
        limits = _limits(task, runs)
    except (RuntimeError, ValueError):
        # An unreadable timestamp or time zone hides the counts, not the task.
        limits = None
    if limits is not None:
        started, set_aside = limits
        of_limit = f"{started} of {limit}" if limit is not None else str(started)
        facts.append(
            ("Today", f"{of_limit} run{'' if (limit or started) == 1 else 's'}")
        )
        if set_aside:
            facts.append(("Set aside", "\n".join(set_aside)))
    return StandingDetail(
        checked_state(standing_state(task, runs), check),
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


def _limits(task: Issue, runs: Iterable[Issue]) -> tuple[int, tuple[str, ...]]:
    """Return how many runs started today, and the items that are set aside."""
    decision = decide_standing_start(
        {
            "now": datetime.now(UTC).isoformat(),
            "timezone": local_timezone_name() or "UTC",
            "recent_runs": [_run_wire(run) for run in runs],
            "findings": None,
            "proposed_items": None,
            "paused": bool(task.task_type_fields.get("paused_at", "").strip()),
            "resumed_at": task.task_type_fields.get("resumed_at") or None,
        }
    )
    return int(decision["started_today"]), tuple(decision["set_aside"])


def _run_wire(run: Issue) -> dict[str, Any]:
    if run.status is Status.READY:
        return {"state": "ready"}
    if run.status is not Status.CLOSED:
        return {"state": "open", "started_at": run.created_at}
    verdict = run.task_type_fields.get("verdict", "")
    items = list(
        dict.fromkeys(
            filter(
                None, map(str.strip, run.task_type_fields.get("item", "").splitlines())
            )
        )
    )
    if not verdict or not items:
        # A person called it off, or another tool closed it. Only the start counts.
        return {"state": "canceled", "started_at": run.created_at}
    return {
        "state": "settled",
        "started_at": run.created_at,
        "ended_at": run.closed_at,
        "verdict": verdict,
        "items": items,
    }


__all__ = ["StandingDetail", "load_standing_detail"]
