"""The runs of a job whose agents were started and that are not settled yet.

A run gets its file as soon as one of its agents started, and keeps it until its
verdict is in the bead store and everybody was told. So a scheduler that stops
in between goes on where it left off. An observing job has no run bead, and its
file only leads to the verdict that the run would have got.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import state

if TYPE_CHECKING:
    from sase.bead.model import Issue

#: How long a run may wait for its first agent, or for its verdict, before a
#: person hears about it.
NOTICE_AFTER = timedelta(hours=6)
#: The same for a check that works but is undecided. What it waits for, such as a
#: nightly job, often comes once a day.
UNDECIDED_NOTICE_AFTER = timedelta(days=2)


@dataclass(frozen=True)
class OpenRun:
    """One run, from its first agent until it is settled."""

    routine: str
    job: str
    run_id: str
    """The job run that started the agents."""

    started_at: str
    project: str
    key: str
    """Key of the standing task."""

    findings: list[dict[str, Any]]
    """What the run works on, and the evidence from before."""

    observe: bool = False
    review: bool = False
    """A person reviews it, and its bead belongs to the review plugin."""

    seen_started: bool = False
    """An agent got past its waits, so the run is not stuck in the queue."""

    ended_at: str = ""
    """When the last agent was first seen to have ended."""

    noticed: list[str] = field(default_factory=list)
    """What a person was told about the run already."""

    last_question: str = ""
    """Why the last try to settle it came to nothing."""

    decision: dict[str, Any] | None = None
    """The core's verdict, saved before the store gets it."""

    @property
    def items(self) -> list[str]:
        return [str(finding["item"]) for finding in self.findings]

    @property
    def label(self) -> str:
        return f"{self.routine}/{self.job}"

    @property
    def external_ref(self) -> str:
        return f"{job_run_ref(self.routine, self.job)}{self.run_id}"

    def save(self) -> None:
        path = _directory(self.routine, self.job) / f"{self.run_id}.json"
        state.atomic_write_json(path, asdict(self))

    def forget(self) -> None:
        path = _directory(self.routine, self.job) / f"{self.run_id}.json"
        path.unlink(missing_ok=True)


def job_run_ref(routine: str, job: str) -> str:
    """Return what the external refs of all runs of one job start with."""
    return f"job-run:{routine}/{job}/"


def has_open_runs(routine: str, job: str) -> bool:
    """Return whether the job has a run to look after."""
    return any(_directory(routine, job).glob("*.json"))


def open_runs(routine: str, job: str) -> list[OpenRun]:
    """Return the runs of the job that are not settled, oldest first."""
    paths = sorted(_directory(routine, job).glob("*.json"))
    return [run for path in paths if (run := _read(path)) is not None]


def open_run(routine: str, job: str, run_id: str) -> OpenRun | None:
    """Return one run of the job, or ``None`` if nothing is left to do for it."""
    return _read(_directory(routine, job) / f"{run_id}.json")


def adopt_open_runs(
    routine: str, job: str, *, project: str, key: str, runs: Sequence[Issue]
) -> None:
    """Look after the open *runs* of this job that have no file here.

    That is so when this machine lost its state. Without this, such a run would
    keep its task from ever starting another one.
    """
    prefix = job_run_ref(routine, job)
    for run in runs:
        run_id = run.external_ref.removeprefix(prefix)
        if run_id == run.external_ref or open_run(routine, job, run_id) is not None:
            continue
        fields: Mapping[str, str] = run.task_type_fields
        items = [item for item in fields.get("item", "").split("\n") if item.strip()]
        evidence = fields.get("evidence", "") if len(items) == 1 else ""
        OpenRun(
            routine=routine,
            job=job,
            run_id=run_id,
            started_at=datetime.fromisoformat(run.created_at).isoformat(),
            project=project,
            key=key,
            findings=[
                {"item": item, "evidence": evidence} for item in items or [project]
            ],
        ).save()


def _directory(routine: str, job: str) -> Path:
    return state.chop_runs_dir(routine, job).parent / "standing_runs"


def _read(path: Path) -> OpenRun | None:
    raw = state.read_json(path)
    if not isinstance(raw, dict):
        return None
    try:
        return OpenRun(**raw)
    except TypeError:
        return None


__all__ = [
    "NOTICE_AFTER",
    "UNDECIDED_NOTICE_AFTER",
    "OpenRun",
    "adopt_open_runs",
    "has_open_runs",
    "job_run_ref",
    "open_run",
    "open_runs",
]
