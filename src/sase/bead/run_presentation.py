"""How a run on a bead, and the bead a run works on, read on every surface."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from rich.text import Text

from sase.bead.model import BeadWorksOn, Issue, Resolution, Status
from sase.bead.standing import STANDING_STATE_STYLES
from sase.bead_time_presentation import (
    bead_age_label,
    bead_date_label,
    bead_day_label,
)
from sase.core import time as core_time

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
_CHECKING = _RunStateStyle("◔", "\x1b[36m", "#87D7FF")
_IN_REVIEW = _RunStateStyle("◈", "\x1b[33m", "#FFD700")
_QUEUED = _RunStateStyle("◌", "\x1b[90m", "#8A8A8A")
_FAILED = _RunStateStyle("✗", "\x1b[31m", "#FF5F5F")

#: How the log of a standing task shows the state of a run, and in which word.
LOG_RUN_STATES: Mapping[str, tuple[_RunStateStyle, str]] = {
    "requested": (_WAITING, "requested"),
    "waiting": (_QUEUED, "waiting"),
    "running": (_RUNNING, "running"),
    "checking": (_CHECKING, "checking"),
    "in_review": (_IN_REVIEW, "in review"),
    "fixed": (_DONE, "fixed"),
    "missed": (_PARTIAL, "missed"),
    "interrupted": (_STOPPED, "interrupted"),
    "already_true": (_DONE, "already true"),
    "canceled": (_STOPPED, "canceled"),
    "unjudged": (_STOPPED, "no verdict"),
}
#: The same for one agent of a run.
LOG_AGENT_STATES: Mapping[str, tuple[_RunStateStyle, str]] = {
    "queued": (_QUEUED, "queued"),
    "working": (_RUNNING, "working"),
    "done": (_DONE, "done"),
    "failed": (_FAILED, "failed"),
    "stopped": (_STOPPED, "stopped"),
}
_STATE_WORDS = {
    "set_aside": "set aside",
    "in_review": "in review",
    "not_due": "not due",
}
_SHOW_YEAR_AFTER = timedelta(days=300)
#: What the counts of a period say, in this order.
_COUNTED = (
    ("fixed", "fixed"),
    ("already_true", "already true"),
    ("missed", "missed"),
    ("interrupted", "interrupted"),
    ("canceled", "canceled"),
    ("unjudged", "without a verdict"),
)


@dataclass(frozen=True)
class _RunView:
    """One run as a row: what state it is in, and what it is about."""

    run_id: str
    glyph: str
    state: str
    headline: str
    cli_style: str
    rich_color: str


def run_view(
    run: Issue, *, relative: bool = True, log_state: str | None = None
) -> _RunView:
    """Describe one run.

    An open run shows its age and its title. An ended one shows how it ended,
    on which day, and its return's summary. Pass ``relative=False`` where the
    text is saved, so that it does not change as time passes. *log_state* is the
    state that the log of its standing task gives it, which knows more.
    """
    logged = LOG_RUN_STATES[log_state] if log_state else None
    if run.status is Status.CLOSED:
        outcome = _outcome(run)
        style = _ENDED_STYLES.get(outcome, _STOPPED)
        if logged:
            style, outcome = logged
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
        if logged:
            style, state = logged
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


# --- The log of a standing task ------------------------------------------------------


def count_label(count: int, word: str) -> str:
    """Return ``1 run`` or ``3 runs``."""
    return f"{count} {word}{'' if count == 1 else 's'}"


def log_counts_label(counts: Mapping[str, int]) -> str:
    """Say how the runs of a period ended, such as ``4 runs · 3 fixed · 1 missed``."""
    ended = [f"{counts[key]} {word}" for key, word in _COUNTED if counts[key]]
    return " · ".join([count_label(counts["runs"], "run"), *ended])


def evidence_change(was: str, now: str | None) -> str:
    """Put two pieces of evidence into one, such as ``739 → 712 lines``."""
    if now is None:
        return f"no longer found, was {was}" if was else "no longer found"
    if not was or was == now:
        return f"still {now}"
    counts = [re.fullmatch(r"([\d,.]+)( .+)?", text) for text in (was, now)]
    if counts[0] and counts[1] and counts[0][2] == counts[1][2]:
        return f"{counts[0][1]} → {now}"
    return f"{was} → {now}"


def log_evidence_label(run: Mapping[str, Any]) -> str:
    """Say in a few words what the checks before and after *run* found.

    A job that names no items only proves that its agents finished, so its runs
    are never called ``ok``.
    """
    items = run["items"]
    if run["agents_finished_only"]:
        gone = items[0]["gone"]
        return {True: "agents finished", False: "check still fails"}.get(gone, "")
    if len(items) > 1:
        known = [item["gone"] for item in items if item["gone"] is not None]
        return f"{sum(known)} of {len(items)} ok" if known else ""
    if not items:
        return ""
    [item] = items
    before = item["before"] or ""
    if item["gone"]:
        return f"{before} → ok" if before else "ok"
    return evidence_change(before, item["after"]) if item["after"] else before


def log_agent_name(agent: Mapping[str, Any]) -> str:
    """Return the name that this machine shows for an agent of the log."""
    from sase.bead.changes.session import change_session_name

    name = str(agent["agent"])
    try:
        return change_session_name(name)
    except (RuntimeError, ValueError):
        return name


def log_attempt_label(run: Mapping[str, Any]) -> str:
    """Return ``2nd try`` and so on, or nothing for a first one."""
    attempt = run["attempt"] or 1
    if attempt < 2:
        return ""
    ending = {1: "st", 2: "nd", 3: "rd"}.get(attempt % 10, "th")
    if attempt % 100 in {11, 12, 13}:
        ending = "th"
    return f"{attempt}{ending} try"


def log_elapsed_label(seconds: int | None) -> str:
    """Return how long an agent took, such as ``35s``, ``25m`` or ``1h51m``."""
    if seconds is None:
        return ""
    minutes, rest = divmod(max(0, seconds), 60)
    if not minutes:
        return f"{rest}s"
    hours, minutes = divmod(minutes, 60)
    if not hours:
        return f"{minutes}m"
    days, hours = divmod(hours, 24)
    return f"{days}d{hours}h" if days else f"{hours}h{minutes:02}m"


def log_day_label(value: str) -> str:
    """Return a day such as ``Dec 30``, with its year only if it was long ago."""
    moment = core_time.parse_local(value)
    if moment is None:
        return ""
    day = core_time.to_local(moment)
    label = f"{day:%b} {day.day}"
    is_old = core_time.local_now() - day > _SHOW_YEAR_AFTER
    return f"{label}, {day.year}" if is_old else label


def log_time_label(value: str) -> str:
    """Return the local time of day, such as ``13:46``."""
    moment = core_time.parse_local(value)
    return f"{moment:%H:%M}" if moment else ""


def log_when_label(value: str) -> str:
    """Return the time of a moment of today, and the day of any other one."""
    moment = core_time.parse_local(value)
    if moment is None:
        return ""
    is_today = core_time.to_local(moment).date() == core_time.local_now().date()
    return log_time_label(value) if is_today else log_day_label(value)


def log_moment_label(value: str) -> str:
    """Return a time, after its day unless that is today."""
    when = log_when_label(value)
    return when if ":" in when else f"{when} {log_time_label(value)}".strip()


def log_commit_label(agent: Mapping[str, Any]) -> str:
    """Return the first commit of *agent*, and how many more there are."""
    commits = [ref for ref in agent["refs"] if ref.startswith("stitch:")]
    if not commits:
        return ""
    sha = commits[0].removeprefix("stitch:").rpartition("@")[2][:7]
    more = len(commits) - 1 + (agent["more_refs"] if len(commits) > 1 else 0)
    return f"{sha} +{more}" if more else sha


def runs_total_label(total: int, shown: int) -> str:
    """Say how much of a standing task's history the rows below cover."""
    label = f"{total} total"
    return f"{label}, newest {shown} shown" if total > shown else label


def works_on_close_label(works_on: BeadWorksOn) -> str:
    """Say what the run's end means for the bead it works on."""
    return "closes when done" if works_on.closes_when_done else "stays open"


# --- The state of a standing task -----------------------------------------------------


def needs_you_label(count: int) -> str:
    """Return ``1 needs you`` or ``2 need you``."""
    return f"{count} {'needs' if count == 1 else 'need'} you"


def standing_state_text(
    state: str,
    *,
    answer: str | None,
    since: str | None,
    until: str | None,
    true_since: str | None = None,
) -> Text:
    """Return the glyph and the words for the state of a task."""
    if state == "open" and answer == "not_due":
        state = "not_due"
    glyph, style = STANDING_STATE_STYLES[state]
    words = _STATE_WORDS.get(state, state)
    if state == "paused" and since:
        words += f" since {log_day_label(since)}"
    elif since and (age := bead_age_label(since)) and age != "now":
        words += f" {age}"
    if until:
        words += f" until {log_day_label(until)}"
    if state == "true" and true_since:
        words += f" · checked {log_moment_label(true_since)}"
    return Text(f"{glyph} {words}", style=style)


__all__ = [
    "LOG_AGENT_STATES",
    "LOG_RUN_STATES",
    "RUNS_SECTION_LABEL",
    "WORKS_ON_LABEL",
    "count_label",
    "evidence_change",
    "log_agent_name",
    "log_attempt_label",
    "log_commit_label",
    "log_counts_label",
    "log_day_label",
    "log_elapsed_label",
    "log_evidence_label",
    "log_moment_label",
    "log_time_label",
    "log_when_label",
    "needs_you_label",
    "run_view",
    "runs_total_label",
    "standing_state_text",
    "works_on_close_label",
]
