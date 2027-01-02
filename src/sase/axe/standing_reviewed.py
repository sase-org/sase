"""Runs that a person reviews, with ``runs.review: each``.

A review plugin makes the task and starts the agent, and its bead is the run.
That bead closes the plugin's way, so the host stores the verdict in its type
fields later. The machine that runs the job also keeps it in a file, which counts
where the bead has none.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pluggy

from sase.bead.model import Issue, Resolution, Status
from sase.core.runner_slots.urgency import configured_job_level
from sase.core.time import parse_local
from sase.macro.directives import has_urgency_directive
from sase.standing_review import StandingReviewError, request_review

from . import state
from .chop_proposal_models import PreparedChopProposal
from .standing_open_run import OpenRun, open_runs

#: Far more verdicts than one decision looks back on.
_MAX_VERDICTS = 500


def ask_for_review(
    plugins: pluggy.PluginManager,
    asked: OpenRun,
    task: Issue,
    *,
    title: str,
    evidence: str,
    proposals: Sequence[PreparedChopProposal],
) -> tuple[str, str | None]:
    """Get the reviewed task for *asked*.

    Returns what the job run says, and the task if it was made just now.

    A task that exists already keeps the findings it was made for. Without a
    file for it here, nobody knows them, and its run counts as neither hit nor
    miss.
    """
    recipe = _recipe(proposals)
    earlier = reviewed_runs(asked.routine, asked.job)
    if not earlier:
        # First the file, so that a crash never leaves a task without one.
        asked.save()
    try:
        answer = request_review(
            plugins,
            standing_id=task.id,
            title=title,
            evidence=evidence,
            recipe=recipe,
        )
    except StandingReviewError:
        if not earlier:
            asked.forget()
        raise
    if not answer.created:
        if not earlier:
            asked.forget()
        return f"{task.id}: the last run is still in review: {answer.task}", None
    asked.save()
    for run in earlier:
        run.forget()
    return f"{task.id}: asked for a run that you review: {answer.task}", answer.task


def _recipe(proposals: Sequence[PreparedChopProposal]) -> str:
    """Return the prompt of the only proposal, with its model and job urgency."""
    if len(proposals) != 1:
        raise StandingReviewError(
            f"a reviewed run has one agent, and the job proposed {len(proposals)}"
        )
    [proposal] = proposals
    job_level = configured_job_level()
    lines = [
        *([f"%model:{proposal.model}"] if proposal.model else []),
        *([f"%effort:{proposal.effort}"] if proposal.effort else []),
        *(
            [f"%u:{job_level}"]
            if job_level is not None and not has_urgency_directive(proposal.prompt)
            else []
        ),
        proposal.prompt.strip(),
    ]
    return "\n".join(lines)


def reviewed_runs(routine: str, job: str) -> list[OpenRun]:
    return [run for run in open_runs(routine, job) if run.review]


def _finished_bead(run: OpenRun, history: Sequence[Issue]) -> Issue | None:
    """Return the plugin's bead that ended *run* as done, if nothing works on it.

    A person can send the work back, and then the newest bead counts. Beads that
    were canceled or replaced say nothing about the statement.
    """
    since = datetime.fromisoformat(run.started_at).replace(microsecond=0)
    for bead in history:
        if bead.task_type == "run":
            continue
        if bead.status is not Status.CLOSED:
            return None
        if closed_at(bead) >= since and bead.resolution is Resolution.DONE:
            return bead
    return None


def unjudged_bead(run: OpenRun, task: Issue, history: Sequence[Issue]) -> Issue | None:
    """Return the finished bead of *run* that still has to get its verdict.

    Misses from before a person resumed *task* don't count, so then none is due.
    """
    bead = _finished_bead(run, history)
    if bead is None or verdict_key(bead) in read_verdicts(run.project, run.key):
        return None
    under_way = run.decision is not None and run.decision["bead"] == verdict_key(bead)
    if not under_way and stored_verdict(bead) is not None:
        return None
    resumed_at = parse_local(task.task_type_fields.get("resumed_at") or "")
    if resumed_at is not None and closed_at(bead) < resumed_at.astimezone(UTC):
        return None
    return bead


def closed_at(bead: Issue) -> datetime:
    """Return when the closed *bead* ended. Beads keep whole seconds."""
    moment = parse_local(bead.closed_at or "")
    if moment is None:
        return datetime.min.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


# --- The verdicts ------------------------------------------------------------------


def verdict_key(bead: Issue) -> str:
    """Name one end of *bead*. A bead that was reopened ends more than once."""
    return f"{bead.id}@{bead.closed_at}"


def stored_verdict(bead: Issue) -> dict[str, str] | None:
    """Return the verdict that *bead* has itself, in the fields of a settled run."""
    from sase.core.bead_read_facade import reviewed_verdict

    found = reviewed_verdict(bead)
    if found is None:
        return None
    return _fields(found["verdict"], found["items"], found["missed_items"])


def verdict_fields(run: OpenRun, decision: Mapping[str, Any]) -> dict[str, str]:
    """Return the core's *decision* on *run* in the fields of a settled run."""
    return _fields(str(decision["verdict"]), run.items, decision["missed_items"])


def _fields(verdict: str, items: list[str], missed: list[str]) -> dict[str, str]:
    return {
        "item": "\n".join(items),
        "verdict": verdict,
        "missed_items": "\n".join(missed),
    }


def read_verdicts(project: str, key: str) -> dict[str, dict[str, str]]:
    """Return the fields that a settled run would have, by :func:`verdict_key`."""
    raw = state.read_json(_verdicts_path(project, key))
    return raw if isinstance(raw, dict) else {}


def save_verdict(run: OpenRun, bead: Issue, decision: Mapping[str, Any]) -> None:
    """Keep the core's *decision* on *bead* on this machine."""
    verdicts = read_verdicts(run.project, run.key)
    verdicts[verdict_key(bead)] = verdict_fields(run, decision)
    newest = dict(list(verdicts.items())[-_MAX_VERDICTS:])
    state.atomic_write_json(_verdicts_path(run.project, run.key), newest)


def decided(run: OpenRun, bead: Issue, decision: Mapping[str, Any]) -> OpenRun:
    """Return *run* with the decision on *bead*, saved before anybody hears of it."""
    run = replace(run, decision={**decision, "bead": verdict_key(bead)})
    run.save()
    return run


def _verdicts_path(project: str, key: str) -> Path:
    return state.axe_state_dir() / "standing" / f"{project}--{key}.verdicts.json"


__all__ = [
    "ask_for_review",
    "closed_at",
    "decided",
    "read_verdicts",
    "reviewed_runs",
    "save_verdict",
    "stored_verdict",
    "unjudged_bead",
    "verdict_fields",
    "verdict_key",
]
