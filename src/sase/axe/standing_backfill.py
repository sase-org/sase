"""Fill in what finished runs don't say, because they ended before SASE saved it.

An older SASE saved neither how the agents of a run ended, nor the verdict on a
reviewed run. The files of those agents stay for two weeks. So each job looks
once at every run that finished in that time, and saves what this machine still
knows.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sase.bead.model import Issue, Status
from sase.core.time import parse_local

from . import state
from .config import ChopConfig
from .standing_endings import unsaved_endings
from .standing_reviewed import closed_at, read_verdicts, stored_verdict, verdict_key
from .standing_store import (
    StandingRefusal,
    StandingStoreError,
    find_standing_task,
    leased_standing_store,
    only_start,
    recent_runs,
    standing_project,
)

_logger = logging.getLogger(__name__)

#: How long an agent's files stay.
_MAX_AGE = timedelta(days=14)
#: How long the scheduler itself saves what a run that just ended lacks.
_MIN_AGE = timedelta(hours=1)
#: How often to look for more runs. A tick in between reads one small file.
_PAUSE = timedelta(hours=1)


def fill_in_finished_runs(routine: str, job: ChopConfig) -> None:
    """Save what the finished runs of *job* lack and this machine still knows.

    Raises :class:`StandingStoreError` if the store can't be read or written.
    Then the runs are looked at again after a while.
    """
    path = _memory_path(routine, job.name)
    memory = state.read_json(path) or {}
    now = datetime.now(UTC)
    last = parse_local(memory.get("looked_at"))
    if (
        job.standing is None
        or job.runs.observe
        or (last is not None and now - last < _PAUSE)
    ):
        return
    project = standing_project(job.target)
    with only_start(project, job.standing) as is_only:
        if not is_only:
            return
        state.atomic_write_json(path, {**memory, "looked_at": now.isoformat()})
        known = memory.get("runs") or ()
        runs = {verdict_key(run): run for run in _finished_runs(project, job, now)}
        if new := [run for name, run in runs.items() if name not in known]:
            _fill_in(f"{routine}/{job.name}", project, job.standing, new)
            done = {"looked_at": now.isoformat(), "runs": list(runs)}
            state.atomic_write_json(path, done)


def _finished_runs(project: str, job: ChopConfig, now: datetime) -> list[Issue]:
    from sase.bead.store_locator import canonical_beads_dir_for_project

    try:
        beads_dir = canonical_beads_dir_for_project(project)
        task = (
            find_standing_task(beads_dir, job.standing)
            if beads_dir and job.standing
            else None
        )
        if beads_dir is None or task is None:
            return []
        runs = recent_runs(beads_dir, task, job.runs)
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        raise StandingStoreError(f"the bead store cannot be read: {exc}") from exc
    return [
        run
        for run in runs
        if run.status is Status.CLOSED and _MIN_AGE <= now - closed_at(run) <= _MAX_AGE
    ]


def _fill_in(label: str, project: str, key: str, runs: list[Issue]) -> None:
    verdicts = read_verdicts(project, key)
    without_endings = [
        run.id for run in runs if unsaved_endings(project, run, archived=True)
    ]
    without_verdict = [
        (run, verdicts[verdict_key(run)])
        for run in runs
        if verdict_key(run) in verdicts and stored_verdict(run) is None
    ]
    if not without_endings and not without_verdict:
        return
    with leased_standing_store(project, holder=f"standing:{label}") as store:
        for run_id in without_endings:
            store.save_endings(project, run_id, archived=True)
        for run, verdict in without_verdict:
            try:
                store.store_verdict(run, verdict)
            except StandingRefusal as exc:
                _logger.warning("Could not copy the verdict on %s: %s", run.id, exc)
        store.publish()


def _memory_path(routine: str, job: str) -> Path:
    return state.chop_runs_dir(routine, job).parent / "standing_backfill.json"


__all__ = ["fill_in_finished_runs"]
