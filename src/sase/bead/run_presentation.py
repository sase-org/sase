"""How a run on a bead, and the bead a run works on, read on every surface."""

from __future__ import annotations

from dataclasses import dataclass

from sase.bead.model import BeadWorksOn, Issue, Resolution, Status
from sase.bead_time_presentation import (
    bead_age_label,
    bead_date_label,
    bead_day_label,
)

RUNS_SECTION_LABEL = "RUNS"
WORKS_ON_LABEL = "For"


@dataclass(frozen=True)
class _RunStateStyle:
    glyph: str
    cli_style: str
    rich_color: str


_RUNNING = _RunStateStyle("●", "\x1b[33m", "#FFD700")
_WAITING = _RunStateStyle("○", "\x1b[36m", "#87D7FF")
_DONE = _RunStateStyle("✓", "\x1b[32m", "#5FD787")
_PARTIAL = _RunStateStyle("◐", "\x1b[33m", "#FFAF5F")
_STOPPED = _RunStateStyle("✗", "\x1b[90m", "#8A8A8A")
_ENDED_STYLES = {
    "done": _DONE,
    "partial": _PARTIAL,
    "fixed": _DONE,
    "already_true": _DONE,
    "missed": _PARTIAL,
}


@dataclass(frozen=True)
class _RunView:
    """One run as a row: what state it is in, and what it is about."""

    run_id: str
    glyph: str
    state: str
    headline: str
    cli_style: str
    rich_color: str


def run_view(run: Issue, *, relative: bool = True) -> _RunView:
    """Describe one run.

    An open run shows its age and its title. An ended one shows how it ended,
    on which day, and its return's summary. Pass ``relative=False`` where the
    text is saved, so that it does not change as time passes.
    """
    if run.status is Status.CLOSED:
        outcome = _outcome(run)
        style = _ENDED_STYLES.get(outcome, _STOPPED)
        day = (
            bead_day_label(run.closed_at)
            if relative
            else bead_date_label(run.closed_at, default="")
        )
        state = f"{outcome} · {day}" if day else outcome
    else:
        running = run.status is Status.IN_PROGRESS or (
            run.task_type == "run" and run.status is Status.OPEN
        )
        style = _RUNNING if running else _WAITING
        state = "running" if running else run.status.value
        age = bead_age_label(run.created_at) if relative else ""
        if age:
            state = f"{state} {age}"
    return _RunView(
        run_id=run.id,
        glyph=style.glyph,
        state=state,
        headline=_headline(run),
        cli_style=style.cli_style,
        rich_color=style.rich_color,
    )


def _outcome(run: Issue) -> str:
    """Return what the run's return says, unless the run was called off."""
    if run.task_type == "run" and (verdict := run.task_type_fields.get("verdict")):
        return verdict
    if run.resolution in (Resolution.CANCELED, Resolution.SUPERSEDED):
        return run.resolution.value
    if run.return_record is not None:
        return run.return_record.outcome.value
    return Status.CLOSED.value


def _headline(run: Issue) -> str:
    summary = (
        run.return_record.summary
        if run.status is Status.CLOSED and run.return_record is not None
        else ""
    )
    if run.task_type == "run":
        items = ", ".join(run.task_type_fields.get("item", "").splitlines())
        proof = summary or run.task_type_fields.get("evidence", "")
        return " · ".join(
            filter(None, (items or run.title, " ".join(proof.splitlines())))
        )
    return summary or run.title


def runs_total_label(total: int, shown: int) -> str:
    """Say how much of a standing task's history the rows below cover."""
    label = f"{total} total"
    return f"{label}, newest {shown} shown" if total > shown else label


def works_on_close_label(works_on: BeadWorksOn) -> str:
    """Say what the run's end means for the bead it works on."""
    return "closes when done" if works_on.closes_when_done else "stays open"


__all__ = [
    "RUNS_SECTION_LABEL",
    "WORKS_ON_LABEL",
    "run_view",
    "runs_total_label",
    "works_on_close_label",
]
