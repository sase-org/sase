"""Ask the log of the standing tasks for the Beads pane, in its snapshot worker."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from sase.bead.run_presentation import log_agent_name
from sase.bead.standing import SHOWN_RUNS

from .beads_data_models import (
    BeadsSnapshot,
    ProjectBead,
    StandingAgent,
    StandingFacts,
)
from .beads_standing import (
    StandingFactsByTask,
    group_standing_runs,
    one_line,
    standing_tasks,
)

if TYPE_CHECKING:
    from sase.axe.standing_log import StandingSource

#: A check or a started agent changes a standing task's state, but no bead. So the
#: log is asked again after this time, also when the stores are unchanged.
_STANDING_TTL_SECONDS = 30.0


def start_standing_read(
    beads: Iterable[ProjectBead],
    beads_dirs: Mapping[str, Path | None],
    display_names: Mapping[str, str],
) -> Future[StandingFactsByTask] | None:
    """Ask the log in a thread, or return ``None`` if there are no standing tasks."""
    found = standing_tasks(beads)
    if not found:
        return None
    pool = ThreadPoolExecutor(1, thread_name_prefix="sase-beads-standing")
    read = pool.submit(_load_standing_facts, found, beads_dirs, display_names)
    pool.shutdown(wait=False)
    return read


def standing_is_fresh(snapshot: BeadsSnapshot | None, now: float) -> bool:
    """Return whether what *snapshot* says about the standing tasks is still new."""
    if snapshot is None:
        return False
    return now - snapshot.standing_read_at < _STANDING_TTL_SECONDS


def with_fresh_standing(snapshot: BeadsSnapshot, now: float) -> BeadsSnapshot:
    """Ask the log again if the last answer is old, without reading the stores."""
    found = [
        ProjectBead(project, group.task)
        for (project, _), group in snapshot.standing.items()
    ]
    if not found or standing_is_fresh(snapshot, now):
        return snapshot
    beads_dirs = {
        name: None if path is None else Path(path)
        for name, path in snapshot.beads_dirs.items()
    }
    facts = _load_standing_facts(found, beads_dirs, snapshot.display_names)
    return with_standing(snapshot, facts, now)


def with_standing(
    snapshot: BeadsSnapshot, facts: StandingFactsByTask, read_at: float
) -> BeadsSnapshot:
    """Return *snapshot* with new *facts* about its standing tasks."""
    if not snapshot.standing or read_at == snapshot.standing_read_at:
        return snapshot
    return replace(
        snapshot,
        standing=group_standing_runs(snapshot.tasks, facts, snapshot.display_names),
        standing_read_at=read_at,
    )


def _load_standing_facts(
    tasks: Sequence[ProjectBead],
    beads_dirs: Mapping[str, Path | None],
    display_names: Mapping[str, str],
) -> StandingFactsByTask:
    """Ask the log about all standing *tasks* at once. Blocks on disk."""
    # The modules of the scheduler import each other, so two threads must not load
    # them at the same time. This runs before the details of a task can need them.
    import sase.axe.standing_agents  # noqa: F401
    from sase.axe.standing_log import standing_overviews

    keys = [(item.project, item.issue.id) for item in tasks]
    try:
        sources = [
            _source(item, beads_dirs[item.project], display_names.get(item.project, ""))
            for item in tasks
        ]
        overviews = standing_overviews(sources, SHOWN_RUNS)
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        return {key: StandingFacts(error=one_line(str(exc))) for key in keys}
    return {
        key: StandingFacts(
            overview.summary,
            overview.runs,
            {
                run_id: tuple(
                    StandingAgent(log_agent_name(agent), agent)
                    for agent in run["agents"]
                )
                for run_id, run in overview.runs.items()
            },
            one_line(overview.error),
        )
        for key, overview in zip(keys, overviews, strict=True)
    }


def _source(
    item: ProjectBead, beads_dir: Path | None, project_name: str
) -> StandingSource:
    from sase.axe.standing_log import StandingSource, source_of_task

    if beads_dir is None:
        raise ValueError("No bead store is available for this project")
    name = project_name or item.project
    try:
        return source_of_task(item.project, name, beads_dir, item.issue)
    except (OSError, RuntimeError, ValueError):
        # Without the jobs of this machine, the store still says a lot.
        return StandingSource(beads_dir, item.project, name, item.issue)


__all__ = [
    "standing_is_fresh",
    "start_standing_read",
    "with_fresh_standing",
    "with_standing",
]
