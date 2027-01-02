"""Standing tasks, their runs and their agents in the Beads pane.

The snapshot worker groups the runs with what :mod:`.beads_standing_log` read.
Nothing here reads a store.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from rich.text import Text

from sase.bead.model import Issue
from sase.bead.plus_one_presentation import PLUS_ONE_RICH_STYLE, plus_one_badge
from sase.bead.run_presentation import (
    LOG_AGENT_STATES,
    LOG_RUN_STATES,
    log_commit_label,
    log_elapsed_label,
    log_evidence_label,
    run_view,
    standing_state_text,
)
from sase.bead.runs import bead_runs
from sase.bead.standing import (
    SHOWN_RUNS,
    run_is_active,
    standing_order,
)
from sase.task_type_presentation import task_type_presentation

from .beads_data_models import (
    BeadsSnapshot,
    ProjectBead,
    StandingAgent,
    StandingFacts,
    StandingRuns,
)
from .types import ARTIFACTS_ACCENTS

if TYPE_CHECKING:
    from sase.axe.standing_detail import StandingDetail

type StandingFactsByTask = Mapping[tuple[str, str], StandingFacts]

_TRIAGE_STYLE = f"bold {ARTIFACTS_ACCENTS['beads']}"
_ID_STYLE = "bold #FFD700"


# --- Groups ---------------------------------------------------------------------------


def standing_tasks(beads: Iterable[ProjectBead]) -> list[ProjectBead]:
    """Return the standing tasks among *beads*."""
    return [item for item in beads if item.issue.task_type == "standing"]


def group_standing_runs(
    tasks: Iterable[ProjectBead],
    facts: StandingFactsByTask,
    display_names: Mapping[str, str],
) -> dict[tuple[str, str], StandingRuns]:
    """Return every standing task with its runs, what needs a person first."""
    tasks = tuple(tasks)
    standing = {
        (item.project, item.issue.id): item.issue for item in standing_tasks(tasks)
    }
    named: dict[tuple[str, str], list[Issue]] = {key: [] for key in standing}
    for item in tasks:
        if (works_on := item.issue.works_on) is not None:
            if (runs := named.get((item.project, works_on.bead_id))) is not None:
                runs.append(item.issue)
    groups = {
        key: StandingRuns(
            task, bead_runs(task.id, named[key]), facts.get(key, StandingFacts())
        )
        for key, task in standing.items()
    }

    def order(key: tuple[str, str]) -> tuple[object, ...]:
        group = groups[key]
        return (
            standing_order(group.state, needs_you=group.needs_you),
            display_names.get(key[0], key[0]),
            group.task.title,
            key,
        )

    return {key: groups[key] for key in sorted(groups, key=order)}


def standing_facts_of(snapshot: BeadsSnapshot) -> StandingFactsByTask:
    """Return what *snapshot* already knows about its standing tasks."""
    return {key: group.facts for key, group in snapshot.standing.items()}


# --- Where a bead belongs -------------------------------------------------------------


def standing_parent(
    snapshot: BeadsSnapshot, project: str, issue: Issue
) -> tuple[str, str] | None:
    """Return the key of the standing task that *issue* is folded under."""
    if issue.works_on is None:
        return None
    key = (project, issue.works_on.bead_id)
    return key if key in snapshot.standing else None


def ordinary_tasks(snapshot: BeadsSnapshot) -> tuple[ProjectBead, ...]:
    """Return the tasks that are neither standing tasks nor runs on one."""
    if not snapshot.standing:
        return snapshot.tasks
    return tuple(
        item
        for item in snapshot.tasks
        if (item.project, item.issue.id) not in snapshot.standing
        and standing_parent(snapshot, item.project, item.issue) is None
    )


def shown_runs(runs: tuple[Issue, ...]) -> tuple[Issue, ...]:
    """Return the newest runs, plus an active one that newer requests pushed out."""
    return (
        *runs[:SHOWN_RUNS],
        *(run for run in runs[SHOWN_RUNS:] if run_is_active(run)),
    )


# --- Rows -----------------------------------------------------------------------------


def standing_task_text(
    group: StandingRuns,
    *,
    expanded: bool,
    triage: bool,
    project_badge: str | None = None,
) -> Text:
    """Render a standing task in two lines: what it says, and how it is doing."""
    task = group.task
    text = _line(_fold(expanded))
    chip = task_type_presentation(task.task_type)
    text.append(f"{chip.glyph} ", style=chip.rich_style)
    if triage:
        text.append("✦ ", style=_TRIAGE_STYLE)
    text.append(f"{task.id} ", style=_ID_STYLE)
    text.append(task.title, style="bold white")
    if badge := plus_one_badge(task.plus_one_count):
        text.append(f"  [{badge}]", style=PLUS_ONE_RICH_STYLE)
    if project_badge:
        text.append(f"  [{project_badge}]", style="dim")
    text.append("\n    ")
    text.append_text(_state_text(group))
    # A long reason is cut off at its end, so the marks come before it.
    marks = group.facts.summary.get("results", ())
    if marks:
        text.append("  ")
    for result in marks:
        mark, _ = LOG_RUN_STATES[result["state"]]
        text.append(mark.glyph, style=mark.rich_color)
    if reason := _reason(group):
        text.append(f"  {reason}", style="dim")
    return text


def _state_text(group: StandingRuns) -> Text:
    summary = group.facts.summary
    checked = summary.get("checked") or {}
    return standing_state_text(
        group.state,
        answer=checked.get("answer"),
        since=summary.get("since"),
        until=summary.get("until"),
        true_since=checked.get("at"),
    )


def _reason(group: StandingRuns) -> str:
    """Return why the task is in its state, and what else needs a person."""
    summary = group.facts.summary
    reasons = [
        group.facts.error,
        summary.get("reason") or "",
        *(need["reason"] for need in summary.get("needs_you", ())),
    ]
    return " · ".join(dict.fromkeys(filter(None, map(one_line, reasons))))


def standing_state_property(group: StandingRuns) -> Text:
    """Render the state as the list does, with the pause reason or the open run."""
    text = _state_text(group)
    summary = group.facts.summary
    why = summary.get("reason" if group.state == "paused" else "run_id")
    if why:
        text.append(f" · {one_line(why)}", style="white")
    return text


def run_row_text(
    run: Issue, facts: StandingFacts, *, expanded: bool, triage: bool
) -> Text:
    """Render one run with the state and the marks that its log gives it."""
    logged = facts.runs.get(run.id)
    row = run_view(run, log_state=logged["state"] if logged else None)
    text = _line("  ").append_text(_fold(expanded))
    text.append(f"{row.glyph} ", style=row.rich_color)
    if triage:
        text.append("✦ ", style=_TRIAGE_STYLE)
    text.append(f"{row.run_id} ", style=_ID_STYLE)
    text.append(f" {row.state}", style=row.rich_color)
    # A reviewed run says more in its return than in its item.
    said = _log_headline(logged) if logged and run.task_type == "run" else row.headline
    text.append(f"  {said}", style="white")
    return text


def _log_headline(logged: Mapping[str, Any]) -> str:
    """Return what a run works on and what its checks found."""
    items = logged["items"]
    if logged["agents_finished_only"] or not items:
        about = one_line(logged["title"])
    else:
        # The row is cut off at its end, so a path keeps only its file name.
        about = one_line(items[0]["item"]).rpartition("/")[2]
        if len(items) > 1:
            about += f" + {len(items) - 1} more"
    return " · ".join(filter(None, (about, one_line(log_evidence_label(logged)))))


def agent_row_text(agent: StandingAgent) -> Text:
    """Render one agent of a run, and what it did or why it didn't."""
    facts = agent.facts
    mark, word = LOG_AGENT_STATES[facts["state"]]
    text = _line("      ")
    text.append(f"{mark.glyph} ", style=mark.rich_color)
    text.append(agent.name, style="#87D7FF")
    tries = f"{facts['tries']} tries" if facts["tries"] > 1 else ""
    did = (facts["model"] or "", log_elapsed_label(facts["seconds"]), tries)
    if said := " ".join(filter(None, did)):
        text.append(f"  {said}", style="dim")
    if commit := log_commit_label(facts):
        text.append(f"  {commit}", style="#FFAF5F")
    text.append("  ")
    if cause := facts["cause"]:
        text.append(one_line(cause["text"]), style="#FFAF5F")
    elif facts["state"] == "done" and facts["summary"]:
        text.append(one_line(facts["summary"]), style="white")
    else:
        text.append(word, style=mark.rich_color)
    return text


def run_notes(run: Issue, facts: StandingFacts) -> list[str]:
    """Return what to say below the agents of an unfolded run."""
    logged = facts.runs.get(run.id)
    if logged is None:
        return [f"Its agents: sase bead show {run.id}"]
    agents = facts.agents.get(run.id, ())
    notes = [one_line(wait) for wait in logged["waits_for"]]
    told = {agent.facts["cause"]["text"] for agent in agents if agent.facts["cause"]}
    if (cause := logged["cause"]) and cause["text"] not in told:
        notes.append(one_line(cause["text"]))
    if not agents and not notes:
        notes.append("No agents known")
    return notes


def agent_search_text(agent: StandingAgent) -> tuple[str, ...]:
    """Return everything that a filter can find an agent by."""
    facts: Mapping[str, Any] = agent.facts
    cause = facts["cause"] or {}
    return (
        agent.name,
        facts["agent"],
        facts["model"] or "",
        facts["summary"] or "",
        cause.get("text", ""),
        cause.get("detail") or "",
        *facts["refs"],
    )


def _line(start: str | Text) -> Text:
    return Text(no_wrap=True, overflow="ellipsis").append_text(
        start if isinstance(start, Text) else Text(start)
    )


def _fold(expanded: bool) -> Text:
    return Text("▾ " if expanded else "▸ ", style=_TRIAGE_STYLE)


def one_line(text: str) -> str:
    """Return *text* without line breaks or runs of spaces."""
    return " ".join(str(text).split())


__all__ = [
    "StandingFactsByTask",
    "agent_row_text",
    "agent_search_text",
    "group_standing_runs",
    "one_line",
    "ordinary_tasks",
    "run_notes",
    "run_row_text",
    "shown_runs",
    "standing_facts_of",
    "standing_parent",
    "standing_state_property",
    "standing_task_text",
    "standing_tasks",
]
