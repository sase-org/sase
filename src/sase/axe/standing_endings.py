"""What each agent of a run did and how it ended, saved on the run's bead.

An agent's files stay on one machine and can be gone within minutes, when
somebody dismisses it. So its ending becomes a contribution to the bead as soon
as it is over. A detached worker does that, and every tick of the scheduler
saves what the worker could not. Saving twice changes nothing.

Agents that only follow the bead of a reviewed run are saved elsewhere, in
:mod:`sase.bead.followers`.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from sase.bead.model import BeadContribution, ContributionOutcome, Issue
from sase.core.time import parse_local

from .standing_agents import RunAgent, look_at_agents
from .standing_causes import cause_of

if TYPE_CHECKING:
    from sase.agent.bead_stop.report import LandedCommit

_MAX_REFS = 12
_MAX_SUMMARY_CHARS = 160


def is_standing_run(beads_dir: Path, bead: Issue) -> bool:
    """Return whether *bead* is a run on a standing task, reviewed ones included."""
    from sase.core.bead_read_facade import show

    if bead.works_on is None:
        return False
    if bead.task_type == "run":
        return True
    try:
        return show(beads_dir, bead.works_on.bead_id).task_type == "standing"
    except KeyError:
        return False


def _run_endings(
    project: str, bead: Issue, *, archived: bool
) -> list[BeadContribution]:
    """Return one contribution for each agent of run *bead* that is over.

    Leaves out an agent whose files don't say how it ended, and returns nothing
    while a turn can't be read or doesn't say yet which agent it belongs to.
    """
    created_at = datetime.fromisoformat(bead.created_at).isoformat()
    look = look_at_agents(project, bead.id, created_at, archived=archived)
    if look.gap or look.booting:
        return []
    found = (
        None
        if agent.working or _follows(agent, bead.id)
        else _contribution(project, bead.id, agent)
        for agent in look.agents
    )
    return [contribution for contribution in found if contribution is not None]


def unsaved_endings(
    project: str, bead: Issue, *, archived: bool = False
) -> list[BeadContribution]:
    """Return the endings that *bead* does not have yet.

    An agent can go on after it was saved. Then its later ending counts. With
    *archived*, the archive of dismissed agents is asked, too. That is for old
    runs, where an agent without any ending need not have vanished.
    """
    saved = {item.agent: item for item in bead.contributions}
    return [
        ending
        for ending in _run_endings(project, bead, archived=archived)
        if ending.agent not in saved or _says_more(ending, saved[ending.agent])
        if ending.finished_at or not archived
    ]


def record_endings(
    beads_dir: Path, project: str, bead: Issue, *, archived: bool = False
) -> None:
    """Write the endings that *bead* lacks to the store."""
    from sase.core.bead_mutation_facade import record_contribution

    for ending in unsaved_endings(project, bead, archived=archived):
        record_contribution(beads_dir, bead.id, ending)


def _says_more(ending: BeadContribution, saved: BeadContribution) -> bool:
    """Return whether *ending* is a later one, or the same one with its cause."""
    if ending.outcome is saved.outcome and ending.cause and not saved.cause:
        return True
    ended = parse_local(ending.finished_at)
    before = parse_local(saved.finished_at)
    return ended is not None and (before is None or ended > before)


def _follows(agent: RunAgent, bead_id: str) -> bool:
    from sase.assigned_bead import FOLLOWS_FIELD, followed_bead_ids

    meta = agent.final.meta
    return bead_id in followed_bead_ids(meta.get(FOLLOWS_FIELD)) and bead_id not in (
        meta.get("bead_id"),
        meta.get("phase_bead_id"),
    )


def _contribution(
    project: str, bead_id: str, agent: RunAgent
) -> BeadContribution | None:
    from sase.bead.contribution_draft import read_contribution_draft

    ended = _outcome(agent)
    if ended is None:
        return None
    outcome, finished_at = ended
    commits = _commits(project, agent)
    draft = read_contribution_draft(
        (turn.identity.artifacts_dir for turn in reversed(agent.turns)), bead_id
    )
    subject = next((commit.subject for commit in commits if commit.subject), "")
    models = (turn.meta.get("model") for turn in reversed(agent.turns))
    starts = (parse_local(turn.meta.get("run_started_at")) for turn in agent.turns)
    started_at = next((start for start in starts if start is not None), None)
    return BeadContribution(
        agent=agent.name,
        outcome=outcome,
        summary=draft or _shortened(subject) or None,
        model=next((str(model) for model in models if model), None),
        started_at=started_at.isoformat() if started_at else None,
        finished_at=finished_at.isoformat() if finished_at else None,
        tries=agent.tries,
        refs=tuple(_ref(commit, project) for commit in commits[:_MAX_REFS]),
        more_refs=max(0, len(commits) - _MAX_REFS),
        cause=cause_of(agent, outcome),
    )


def _outcome(
    agent: RunAgent,
) -> tuple[ContributionOutcome, datetime | None] | None:
    """Return how *agent* ended and when, or ``None`` if its files don't say.

    Only an agent that vanished has no end.
    """
    from sase.agent._user_kill_intent import has_user_kill_intent

    final = agent.final
    if agent.outcome:
        finished_at = _finished_at(agent)
        if agent.end == "finished" and not final.hijacked:
            return ContributionOutcome.DONE, finished_at
        if agent.outcome == "failed":
            return ContributionOutcome.FAILED, finished_at
        return ContributionOutcome.STOPPED, finished_at
    never_started = not any(turn.meta.get("run_started_at") for turn in agent.turns)
    dismissed = final.done is not None
    if (
        final.hijacked
        or (dismissed and never_started)
        or has_user_kill_intent(final.identity.artifacts_dir)
    ):
        return ContributionOutcome.STOPPED, _finished_at(agent)
    if final.meta.get("stopped_at"):
        # It came to its end, and what it said about that was deleted.
        return None
    return ContributionOutcome.FAILED, None


def _finished_at(agent: RunAgent) -> datetime | None:
    """Return when the agent ended, as exactly as its last turn still tells."""
    from sase.agent._user_kill_types import USER_KILL_INTENT_MARKER
    from sase.agent.ending_marker import ENDING_MARKER

    final = agent.final
    for said in ((final.done or {}).get("finished_at"), final.meta.get("stopped_at")):
        if (moment := parse_local(said)) is not None:
            return moment
    directory = Path(final.identity.artifacts_dir)
    for name in ("done.json", USER_KILL_INTENT_MARKER, ENDING_MARKER):
        try:
            return parse_local((directory / name).stat().st_mtime)
        except OSError:
            continue
    return None


def _commits(project: str, agent: RunAgent) -> list[LandedCommit]:
    from sase.agent.bead_stop.commits import landed_commits
    from sase.agent.bead_stop.report import unique_commits

    return list(
        unique_commits(
            commit
            for turn in agent.turns
            for commit in landed_commits(
                turn.identity.artifacts_dir, turn.meta, project
            )
        )
    )


def _ref(commit: LandedCommit, project: str) -> str:
    from sase.bead.followers import commit_ref

    return commit_ref("" if commit.repo == project else commit.repo, commit.sha)


def _shortened(text: str) -> str:
    if len(text) <= _MAX_SUMMARY_CHARS:
        return text
    return f"{text[: _MAX_SUMMARY_CHARS - 1].rstrip()}…"


__all__ = ["is_standing_run", "record_endings", "unsaved_endings"]
