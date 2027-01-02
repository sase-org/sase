"""Everything a detail view says about one standing task. Blocks on disk."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sase.axe.standing_inventory import check_label
from sase.axe.standing_log import StandingSource, source_of_task, standing_log
from sase.bead.model import Issue
from sase.bead.run_presentation import count_label, log_day_label
from sase.bead.standing import SHOWN_RUNS
from sase.bead_time_presentation import bead_age_label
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
    total, runs = run_page(beads_dir, task.id, SHOWN_RUNS)
    try:
        source = source_of_task(project, "", beads_dir, task)
        checked = (
            check_label(source.check)
            if source.job
            else "No job configured on this machine"
        )
    except (OSError, RuntimeError, ValueError) as exc:
        source = StandingSource(beads_dir, project, "", task)
        checked = f"Unavailable: {str(exc).splitlines()[0]}"
    answer = standing_log([source], "task", limit=1)
    [facts] = answer["tasks"]
    return StandingDetail(
        facts["state"], total, tuple(runs), tuple(_facts(facts, checked))
    )


def _facts(task: dict[str, Any], checked: str) -> list[tuple[str, str]]:
    facts = [("Last check", checked)]
    if task["state"] == "waiting":
        age = bead_age_label(task["since"])
        waited = f"for {age}" if age and age != "now" else ""
        waits = (task["run_id"], waited, task["reason"])
        facts.insert(0, ("Waiting", " · ".join(filter(None, waits))))
    started, limit = task["today"]["started"], task["today"]["per_day"]
    of_limit = f"{started} of " if limit is not None else ""
    runs = count_label(started if limit is None else limit, "run")
    facts.append(("Today", f"{of_limit}{runs}"))
    if task["set_aside"]:
        lines = [
            f"{aside['item']} until {log_day_label(aside['until'])}"
            for aside in task["set_aside"]
        ]
        facts.append(("Set aside", "\n".join(lines)))
    return facts


__all__ = ["StandingDetail", "load_standing_detail"]
