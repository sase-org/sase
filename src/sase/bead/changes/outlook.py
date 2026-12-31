"""What happens next to a change a person just made to a bead.

:func:`watch_person_changes` runs before the write and the watch's ``replies``
after it, so a reply covers only what that command changed. Only a change some
agent has to read gets one.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from sase.bead.changes.origin import resolve_bead_event_origin
from sase.bead.changes.render import printable
from sase.bead.changes.session import (
    OTHER_AGENTS_MUST_READ,
    change_session_id,
    change_session_name,
)
from sase.bead.model import Issue, Status
from sase.core.bead_changes_facade import (
    BeadSessionRecord,
    list_session_records,
    query_bead_changes,
)

if TYPE_CHECKING:
    from sase.core.agent_scan_wire import AgentArtifactRecordWire
    from sase.monitor.models import MonitorRecord

_logger = logging.getLogger(__name__)

_WORKED_STATUSES = frozenset({Status.CLAIMED, Status.IN_PROGRESS})
_ENDED_STATES = frozenset({"finished", "none"})
_MOST_SENTENCES = 2

AgentState = Literal[
    "working",
    "monitoring",
    "asking",  # Waiting for a person's answer.
    "starting",  # Queued, starting up, or between two turns.
    "finished",
    "elsewhere",  # On another machine.
    "none",
]

#: How one agent and several see a change, in the order a summary counts them.
_WHEN: dict[AgentState, tuple[str, str]] = {
    "working": ("now", "now"),
    "monitoring": ("when its monitor finishes", "when their monitors finish"),
    "asking": ("when you answer it", "when you answer them"),
    "starting": ("when it starts", "when they start"),
    "elsewhere": ("after its machine syncs", "after their machines sync"),
}


@dataclass(frozen=True)
class _AgentOutlook:
    """What one agent on a bead is doing, and so when it can see a change."""

    state: AgentState
    agent: str = ""
    tracked: bool = True
    """Whether SASE records what this agent reads. If not, nothing reminds it."""

    monitor: MonitorRecord | None = None
    """The running monitor of a ``monitoring`` agent."""

    machine: str = ""
    """Where an ``elsewhere`` agent runs, when that is known."""

    follows: bool = False
    """Whether the agent follows the bead rather than owns it."""


@dataclass(frozen=True)
class NoteOutlook:
    """Who would see a note on one bead, and when."""

    state: AgentState
    agent: str
    """The agent *line* names, or an empty string when nobody works on the bead."""

    line: str


@dataclass(frozen=True)
class PersonChangeWatch:
    """The events each bead had before a person's command changed it."""

    beads_dir: Path
    known: Mapping[str, tuple[str, ...]]

    def published(self, bead_id: str) -> Issue:
        """Return the bead as it is once the command's write was published.

        Publishing merges what other clones wrote, such as an agent's claim, so
        the copy the write itself returned may not know who works on the bead.
        """
        from sase.core.bead_read_facade import show

        return show(self.beads_dir, bead_id)

    def replies(self, bead_ids: Iterable[str]) -> list[str]:
        """Return what happens next.

        One line per agent, or one line per bead when the bead has followers and
        more than two agents to name.

        *bead_ids* are the beads the command wrote. One the watch did not start
        with was closed or reopened along with a bead the person named.
        """
        try:
            changed = [
                self.published(bead_id)
                for bead_id in dict.fromkeys(bead_ids)
                if self._changed(bead_id)
            ]
            outlooks = _bead_agent_outlooks(changed) if changed else None
        except Exception as exc:  # noqa: BLE001 - the change itself is saved.
            _logger.warning("Could not tell who sees a bead change: %s", exc)
            return []
        return [] if outlooks is None else _render_outlooks(outlooks)

    def _changed(self, bead_id: str) -> bool:
        known = self.known.get(bead_id)
        if known is None:
            return True
        found = query_bead_changes(
            self.beads_dir,
            bead_id,
            seen_ids=known,
            other_agents=OTHER_AGENTS_MUST_READ,
        )
        return bool(found.changes)


def watch_person_changes(
    beads_dir: Path, bead_ids: Iterable[str]
) -> PersonChangeWatch | None:
    """Note what *bead_ids* hold now, or return ``None`` unless a person writes.

    A store inside the project's own repository gets no replies: its changes
    reach an agent only with the project's commits.
    """
    from sase.bead._sync_diagnostics import is_in_tree_beads_dir

    try:
        if resolve_bead_event_origin() != "human" or is_in_tree_beads_dir(beads_dir):
            return None
        return PersonChangeWatch(
            beads_dir,
            {
                bead_id: query_bead_changes(
                    beads_dir, bead_id, other_agents=OTHER_AGENTS_MUST_READ
                ).event_ids
                for bead_id in dict.fromkeys(bead_ids)
            },
        )
    except Exception as exc:  # noqa: BLE001 - the write reports its own errors.
        _logger.warning("Could not watch a bead change: %s", exc)
        return None


def note_outlook(beads_dir: Path, issue: Issue) -> NoteOutlook | None:
    """Return who would see a note that a person adds to *issue* now.

    ``None`` means SASE cannot say: the store is inside the project's own
    repository, whose changes travel with its commits, or the lookup failed.
    """
    from sase.bead._sync_diagnostics import is_in_tree_beads_dir

    try:
        if is_in_tree_beads_dir(beads_dir):
            return None
        outlooks = _bead_agent_outlooks([issue])
    except Exception as exc:  # noqa: BLE001 - a note never needs this.
        _logger.warning("Could not tell who would see a note: %s", exc)
        return None
    if outlooks is None:
        return None
    first, *others = outlooks[issue.id]
    agent = "" if first.state == "none" else printable(first.agent)
    more = f" (+{len(others)} more)" if others else ""
    return NoteOutlook(first.state, agent, f"{_short_sentence(agent, first)}{more}")


def print_replies(watch: PersonChangeWatch | None, bead_ids: Iterable[str]) -> None:
    """Print what happens next to the changes *watch* covers."""
    if watch is not None:
        for line in watch.replies(bead_ids):
            print(line)


def _render_outlooks(outlooks: Mapping[str, Sequence[_AgentOutlook]]) -> list[str]:
    """Return one sentence per agent, or one per bead for a crowd with followers."""
    if len(outlooks) == 1:
        (agents,) = outlooks.values()
        if _is_crowd(agents):
            return [f"{_summary(agents)}."]
        several = len(agents) > 1
        return [
            _sentence(f"Agent {item.agent}" if several else "Its agent", item)
            for item in agents
        ]
    lines = []
    for bead_id, agents in outlooks.items():
        active = [item for item in agents if item.state not in _ENDED_STATES]
        if _is_crowd(active):
            lines.append(f"On {bead_id}, {_summary(active)}.")
        else:
            lines.extend(_sentence(f"The agent on {bead_id}", item) for item in active)
    return lines or ["No agent is running on these beads."]


def _is_crowd(agents: Sequence[_AgentOutlook]) -> bool:
    return len(agents) > _MOST_SENTENCES and any(item.follows for item in agents)


def _summary(agents: Sequence[_AgentOutlook]) -> str:
    """Count the agents by when each will see a change, without a final period."""
    unsure = [
        item
        for item in agents
        if item.state in {"working", "monitoring"} and not item.tracked
    ]
    counts = Counter(item.state for item in agents if item not in unsure)
    clauses: list[str] = []
    for state, (one, many) in _WHEN.items():
        if count := counts[state]:
            noun = "agent" if count == 1 else "agents"
            subject = str(count) if clauses else f"{count} {noun} will see this"
            clauses.append(f"{subject} {one if count == 1 else many}")
    sentences = [", ".join(clauses)] if clauses else []
    if unsure:
        them = "it" if len(unsure) == 1 else "them"
        noun = "more" if clauses else ("agent" if len(unsure) == 1 else "agents")
        sentences.append(
            f"{len(unsure)} {noun} may not see this: SASE is not tracking {them}"
        )
    return ". ".join(sentences)


def _sentence(subject: str, outlook: _AgentOutlook) -> str:
    untracked = "but SASE is not tracking what it reads, so it may not see this"
    match outlook.state:
        case "working" if outlook.tracked:
            return f"{subject} will see this after its next sase command."
        case "working":
            return f"{subject} is running, {untracked}."
        case "monitoring":
            next_step = (
                "and will see this when that finishes" if outlook.tracked else untracked
            )
            separator = " " if outlook.tracked else ", "
            waiting = f"is waiting on a monitor ({_monitor_label(outlook.monitor)})"
            return f"{subject} {waiting}{separator}{next_step}."
        case "asking":
            return (
                f"{subject} is waiting for an answer from you "
                "and will see this when it continues."
            )
        case "starting":
            return f"{subject} will see this when its next turn starts."
        case "finished":
            return f"{subject} has already finished and will not see this."
        case "elsewhere" if outlook.machine:
            return (
                f"{subject} runs on {outlook.machine} "
                "and will see this after that machine syncs its beads."
            )
        case "elsewhere":
            return (
                f"{subject} is not on this machine. If it runs on another one, "
                "it will see this after that machine syncs its beads."
            )
        case _:
            return "No agent is running on this bead."


def _short_sentence(agent: str, outlook: _AgentOutlook) -> str:
    """Return the form of :func:`_sentence` that fits on one row of a dialog."""
    match outlook.state:
        case "working" | "monitoring" if not outlook.tracked:
            return f"{agent} may not see this: SASE is not tracking it."
        case "working":
            return f"{agent} sees this after its next sase command."
        case "monitoring":
            return f"{agent} sees this when its monitor finishes."
        case "asking":
            return f"{agent} sees this when you answer it."
        case "starting":
            return f"{agent} sees this when its next turn starts."
        case "finished":
            return f"{agent} has finished and will not see this."
        case "elsewhere":
            return (
                f"{agent} sees this after {outlook.machine or 'its machine'} "
                "syncs its beads."
            )
        case _:
            return "No agent is working on this bead."


def _monitor_label(monitor: MonitorRecord | None) -> str:
    if monitor is None:
        return "unknown command"
    label = printable(monitor.label)
    age = monitor_age(monitor)
    return f"{label}, {age}" if age else label


def monitor_age(monitor: MonitorRecord) -> str:
    """Return how long a running monitor has run, such as ``8m so far``."""
    from sase.bead_time_presentation import bead_age_label

    age = "" if monitor.started_at is None else bead_age_label(monitor.started_at)
    if not age:
        return ""
    return "just started" if age == "now" else f"{age} so far"


def _bead_agent_outlooks(
    issues: Sequence[Issue],
) -> dict[str, tuple[_AgentOutlook, ...]] | None:
    """Return the agents on each bead and what each is doing.

    The assigned agent comes first. Agents that ended are left out while
    another one is active; a bead always has at least one entry. ``None`` means
    this machine's agent index cannot say.
    """
    records = {
        issue.id: {
            change_session_name(record.session_id): record
            for record in list_session_records(issue.id)
        }
        for issue in issues
    }
    names = {
        issue.id: tuple(dict.fromkeys((*_assigned_agent(issue), *records[issue.id])))
        for issue in issues
    }
    members = session_turns({name for found in names.values() for name in found})
    if members is None:
        return None
    outlooks = {}
    for issue in issues:
        found = []
        for name in names[issue.id]:
            record = records[issue.id].get(name)
            outlook = agent_outlook(issue, name, members[name], record)
            follows = record is not None and record.role == "follower"
            found.append(replace(outlook, follows=follows))
        active = [item for item in found if item.state not in _ENDED_STATES]
        ended = [item for item in found if item.state == "finished"]
        outlooks[issue.id] = tuple(active or ended[:1] or [_AgentOutlook("none")])
    return outlooks


def _assigned_agent(issue: Issue) -> tuple[str, ...]:
    assignee = issue.assignee.strip()
    if not assignee or "@" in assignee:
        return ()
    return (change_session_name(change_session_id(assignee)),)


def session_turns(
    names: set[str],
) -> dict[str, list[AgentArtifactRecordWire]] | None:
    """Return every recorded turn of each session, oldest first.

    ``None`` means this machine has no agent index to ask.
    """
    if not names:
        return {}
    from sase.bead._stranded_facts_snapshot import record_matches_assignee
    from sase.core.agent_scan_facade import (
        default_agent_artifact_index_path,
        query_agent_artifact_index_bounded,
    )
    from sase.core.agent_scan_wire import (
        AgentArtifactIndexQueryWire,
        AgentArtifactScanOptionsWire,
    )
    from sase.core.paths import sase_projects_dir

    index = default_agent_artifact_index_path()
    if not index.is_file():
        return None
    scan = query_agent_artifact_index_bounded(
        index,
        sase_projects_dir(),
        AgentArtifactIndexQueryWire(
            recent_completed_limit=None,
            include_hidden=True,
            candidate_filter={
                "kind": "any",
                "filters": [
                    {"kind": "equals", "field": field, "value": name}
                    for name in sorted(names)
                    for field in ("agent_session", "agent_name")
                ],
            },
        ),
        AgentArtifactScanOptionsWire(
            only_workflow_dirs=("ace-run",),
            include_prompt_step_markers=False,
            include_raw_prompt_snippets=False,
        ),
    )
    if scan is None:
        return None
    ordered = sorted(scan.records, key=lambda member: member.timestamp)
    return {
        name: [member for member in ordered if record_matches_assignee(member, name)]
        for name in names
    }


def agent_outlook(
    issue: Issue,
    name: str,
    members: Sequence[AgentArtifactRecordWire],
    record: BeadSessionRecord | None,
) -> _AgentOutlook:
    """Return what the agent behind *members*, its turns oldest first, is doing."""
    from sase.agent._running_listing_common import record_is_live
    from sase.bead._stranded_facts_members import member_facts, record_is_remote
    from sase.monitor.models import MonitorRecord, is_monitor_member_record

    tracked = record is not None and record.baseline is not None
    turns = [turn for turn in members if may_work_on(turn, issue.id)]
    if not turns:
        # Only an agent this machine never ran leaves no trace at all.
        worked = issue.status in _WORKED_STATUSES and record is None
        return _AgentOutlook("elsewhere" if worked else "none", name)

    for turn in reversed(turns):
        if turn.has_done_marker:
            continue
        if record_is_remote(turn):
            meta = turn.agent_meta
            machine = (meta.source_machine if meta is not None else None) or ""
            return _AgentOutlook("elsewhere", name, machine=printable(machine))
        if is_monitor_member_record(turn):
            monitor = MonitorRecord.from_record(turn)
            if monitor.monitor_state == "running" and record_is_live(turn):
                return _AgentOutlook("monitoring", name, tracked, monitor)
            if monitor.monitor_state == "staged":
                return _AgentOutlook("starting", name, tracked)
            continue
        facts = member_facts(turn)
        if not facts["process_live"]:
            continue
        if facts["turn_kind"] == "gate" or facts["lifecycle"] == "asking":
            return _AgentOutlook("asking", name, tracked)
        if facts["lifecycle"] in {"waiting", "queued", "starting"}:
            return _AgentOutlook("starting", name, tracked)
        if facts["staged_handoff"]:
            # It is handing over to a monitor, a gate or another turn.
            return _AgentOutlook("starting", name, tracked)
        if (record is not None and record.has_cutoff) or facts["finalizing"]:
            return _AgentOutlook("finished", name, tracked)
        return _AgentOutlook("working", name, tracked)

    last = member_facts(turns[-1])
    if (
        last["handoff_inflight"]
        or last["recovery_in_flight"]
        or (last["followup_pending"] and not last["followup_outcome"])
        or (last["staged_handoff"] and not last["staged_delivered"])
    ):
        return _AgentOutlook("starting", name, tracked)
    return _AgentOutlook("finished" if last["lifecycle"] == "done" else "none", name)


def may_work_on(turn: AgentArtifactRecordWire, bead_id: str) -> bool:
    """Return whether *turn* works on the bead; some turns name no bead."""
    meta = turn.agent_meta
    return meta is not None and meta.bead_id in {None, "", bead_id}


__all__ = [
    "AgentState",
    "NoteOutlook",
    "PersonChangeWatch",
    "agent_outlook",
    "may_work_on",
    "monitor_age",
    "note_outlook",
    "print_replies",
    "session_turns",
    "watch_person_changes",
]
