"""Who follows a bead, and what each follower did.

The change records of :mod:`sase.bead.changes` say who follows the bead and what
each agent has read. State, model and times come from the run records, and
references from the code behind ``wait.results``. All of these are local.

A contribution saved on the bead (:mod:`sase.bead.contributions`) replaces the
run records of the agent that it describes. It also lists followers that ran on
another machine, or whose run records are gone.

Integrations ask here instead of parsing ``sase bead show``::

    load_followers(issue, viewer=None).to_wire()
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from sase.bead.changes.followers import BeadFollowers, bead_readers, first_try
from sase.bead.changes.session import (
    OTHER_AGENTS_MUST_READ,
    BeadChangeSession,
    change_session_id,
    change_session_name,
    owning_beads_dir,
    role_must_read,
)
from sase.bead.contribution_draft import read_contribution_draft
from sase.bead.model import (
    BeadContribution,
    BeadNote,
    ContributionOutcome,
    Issue,
)
from sase.core import time as core_time
from sase.core.bead_changes_facade import BeadChange, query_bead_changes

if TYPE_CHECKING:
    from sase.core.agent_scan_wire import AgentArtifactRecordWire

_logger = logging.getLogger(__name__)

FollowerState = Literal[
    "done",
    "failed",
    "stopped",
    "working",
    "asking",  # Waiting for a person's answer.
    "waiting",  # Its first turn has not started.
    "elsewhere",  # On another machine.
    "unknown",  # Its run record is gone.
]

_ENDED_STATES = frozenset({"done", "failed", "stopped"})
_MAX_REFS = 12
_MAX_REASON_CHARS = 100
_SHA_CHARS = 12
_REF_RE = re.compile(r"[a-z][a-z0-9_-]*:[^\s:/][^\s]*")
_DIED = "ended without finishing"


@dataclass(frozen=True)
class BeadFollower:
    """One follower of a bead. All tries of a retried agent count as one."""

    name: str
    """The full name this machine shows for the agent."""

    state: FollowerState
    model: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    tries: int = 1

    waits_for: tuple[str, ...] = ()
    """Agents it was launched to wait for, whether or not they have finished."""

    pending_waits: tuple[str, ...] = ()
    """The agents in *waits_for* that have not finished."""

    summary: str | None = None
    """What the agent says it contributed."""

    reason: str | None = None
    """Why it failed."""

    refs: tuple[str, ...] = ()
    """Its reports, commits and saved diffs, at most 12."""

    more_refs: int = 0
    """How many references *refs* leaves out."""

    unread: tuple[str, ...] = ()
    """IDs of the changes it has to read and has not read."""

    finished_before: tuple[str, ...] = ()
    """IDs of the changes that came too late for it."""

    results_hidden: bool = False
    """Whether the viewer must not see the summary, reason and references yet."""

    run_names: tuple[str, ...] = ()
    """The name of each try. Not part of the wire format."""

    saved: bool = False
    """Whether this comes from the bead. Not part of the wire format."""

    @property
    def ended(self) -> bool:
        return self.state in _ENDED_STATES

    def to_wire(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "state": self.state,
            "model": self.model,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "outcome": self.state if self.ended else None,
            "tries": self.tries,
            "waits_for": list(self.waits_for),
            "summary": self.summary,
            "reason": self.reason,
            "refs": list(self.refs),
            "more_refs": self.more_refs,
            "unread": list(self.unread),
            "finished_before": list(self.finished_before),
            "results_hidden": self.results_hidden,
        }


@dataclass(frozen=True)
class BeadFollowerView:
    """The followers of one bead as one viewer may see them, in launch order."""

    bead_id: str
    followers: tuple[BeadFollower, ...] = ()

    owner: str = ""
    """The agent that returns the bead, or an empty string when none is known."""

    viewer_follows: bool = False
    """Whether the viewer is an agent that follows this bead."""

    change_labels: Mapping[str, str] = field(default_factory=dict)
    """What to call each change, such as ``note 2``, by change ID."""

    def includes(self, agent_name: str) -> bool:
        """Return whether *agent_name* is the owner or a follower of the bead.

        Any turn or retry of one counts.
        """
        try:
            name = change_session_name(change_session_id(agent_name))
        except Exception:  # noqa: BLE001 - an unusual name belongs to nobody.
            return False
        members = [self.owner, *(follower.name for follower in self.followers)]
        return _original(name) in {_original(member) for member in members if member}

    def to_wire(self) -> list[dict[str, Any]]:
        return [follower.to_wire() for follower in self.followers]


def load_followers(
    issue: Issue,
    viewer: BeadChangeSession | None,
    *,
    beads_dir: Path | str | None = None,
) -> BeadFollowerView:
    """Return the followers of *issue* as *viewer* may see them.

    *viewer* is the agent that looks, or ``None`` for a person. A follower that
    is still working gets only the results of the agents it waits for, directly
    or not, so that the members of a swarm reach their findings independently.
    Everyone else sees everything.

    *beads_dir* is the store *issue* came from; without it, the store is looked
    up. Records that cannot be read are logged and leave the list empty.
    """
    follows = viewer is not None and not viewer.is_owner and viewer.bead_id == issue.id
    owner = ""
    try:
        readers = bead_readers(issue.id)
        owner = _owner_name(issue, readers)
        if not issue.contributions and all(
            record.role == "owner" for _, record in readers.records
        ):
            return BeadFollowerView(issue.id, owner=owner, viewer_follows=follows)
        reader = (
            change_session_name(viewer.session_id)
            if follows and viewer is not None
            else None
        )
        found = query_bead_changes(
            owning_beads_dir(issue.id) if beads_dir is None else beads_dir,
            issue.id,
            other_agents=OTHER_AGENTS_MUST_READ,
        )
        return BeadFollowerView(
            issue.id,
            followers=_followers(issue, readers, found.changes, reader, owner),
            owner=owner,
            viewer_follows=follows,
            change_labels=_change_labels(found.changes, issue.notes),
        )
    except Exception as exc:  # noqa: BLE001 - the bead itself still shows.
        _logger.warning("Could not list who follows bead %s: %s", issue.id, exc)
        return BeadFollowerView(issue.id, owner=owner, viewer_follows=follows)


def _original(name: str) -> str:
    """Return the agent that *name* retries, however long ago that was."""
    from sase.agent.names import retry_source_name

    while (previous := retry_source_name(name)) is not None:
        name = previous
    return name


def unsaved_contributions(
    issue: Issue, *, beads_dir: Path | str, agent: str | None = None
) -> list[BeadContribution]:
    """Return what followers of *issue* did and the bead does not say yet.

    Covers every follower that has ended, or only *agent* when it is given.
    """
    return [
        BeadContribution(
            agent=change_session_id(row.name),
            outcome=ContributionOutcome(row.state),
            summary=row.summary,
            model=row.model,
            started_at=row.started_at,
            finished_at=row.finished_at,
            tries=row.tries,
            refs=row.refs,
            more_refs=row.more_refs,
            unread=row.unread,
        )
        for row in load_followers(issue, None, beads_dir=beads_dir).followers
        if row.ended and not row.saved and (agent is None or agent in row.run_names)
    ]


def bead_owner_name(issue: Issue) -> str:
    """Return the agent that returns *issue*, or an empty string."""
    return _owner_name(issue, bead_readers(issue.id))


def _owner_name(issue: Issue, readers: BeadFollowers) -> str:
    assignee = issue.assignee.strip()
    if assignee and "@" not in assignee:
        return change_session_name(change_session_id(assignee))
    owners = [name for name, record in readers.records if record.role == "owner"]
    return owners[0] if len(owners) == 1 else ""


@dataclass(frozen=True)
class _Try:
    """One run of an agent, under its own name."""

    name: str
    turns: tuple[AgentArtifactRecordWire, ...]


@dataclass(frozen=True)
class _Member:
    """One agent of the swarm with all its tries, oldest first."""

    name: str
    tries: tuple[_Try, ...]
    state: FollowerState
    reason: str | None

    @property
    def turns(self) -> tuple[AgentArtifactRecordWire, ...]:
        return tuple(turn for run in self.tries for turn in run.turns)


def _launch_order(
    member: _Member, saved: BeadContribution | None
) -> tuple[bool, str, str]:
    """Sort by launch, with the agents that have no run on this machine last."""
    if turns := member.turns:
        return False, turns[0].timestamp, member.name
    return True, (saved.started_at if saved else None) or "", member.name


def _ran_since(member: _Member, saved: BeadContribution) -> bool:
    """Return whether *member*'s runs say more than its contribution does."""
    if member.state in {"unknown", "elsewhere"}:
        return False
    if member.state not in _ENDED_STATES:
        return True
    ended = core_time.parse_local(_finished_at(member))
    if ended is None:
        return len(member.tries) > saved.tries
    saved_end = core_time.parse_local(saved.finished_at)
    return saved_end is None or ended > saved_end


def _followers(
    issue: Issue,
    readers: BeadFollowers,
    changes: Sequence[BeadChange],
    reader: str | None,
    owner: str,
) -> tuple[BeadFollower, ...]:
    records = dict(readers.records)
    contributions = {
        change_session_name(contribution.agent): contribution
        for contribution in issue.contributions
    }
    # The reader's own record can be missing; what it waits for still counts.
    names = {*records, *contributions, *([reader] if reader else [])}
    roots = {name: first_try(name, names) for name in names}
    members = _members(issue, readers, roots)
    owners = {roots[name] for name, record in records.items() if record.role == "owner"}
    if owner:
        # It has no record here if it ran on another machine, or long ago.
        first = _original(owner)
        owners |= {root for root in roots.values() if _original(root) == first}
    waits = _waits(members, roots)
    visible = None if reader is None else _reachable(roots[reader], waits)
    missed = _missed_changes(readers, changes)

    listed = [
        member
        for member in members.values()
        if member.name not in owners
        and any(
            run.name in records or run.name in contributions for run in member.tries
        )
    ]
    saved = {
        member.name: contributions[member.name]
        for member in listed
        if member.name in contributions
        and not _ran_since(member, contributions[member.name])
    }
    listed.sort(key=lambda member: _launch_order(member, saved.get(member.name)))
    found = _refs(
        member
        for member in listed
        if member.name not in saved and (visible is None or member.name in visible)
    )

    followers = []
    for member in listed:
        hidden = visible is not None and member.name not in visible
        kept = saved.get(member.name)
        if kept is None:
            refs = found.get(member.name, [])
            row = BeadFollower(
                name=member.name,
                state=member.state,
                model=_model(member),
                started_at=_started_at(member),
                finished_at=_finished_at(member),
                tries=len(member.tries),
                summary=_draft(member, issue.id),
                refs=tuple(refs[:_MAX_REFS]),
                more_refs=max(0, len(refs) - _MAX_REFS),
            )
        else:
            row = _saved_follower(member.name, kept)
        # Reading the bead is what this agent is doing right now.
        if reader is None or roots[reader] != member.name:
            last = member.tries[-1].name
            unread, too_late = (
                _split_missed(missed.get(last, ()), row.finished_at)
                if last in records or kept is None
                else (kept.unread, _changed_after(kept, changes))
            )
            row = replace(row, unread=unread, finished_before=too_late)
        if hidden:
            row = replace(row, summary=None, refs=(), more_refs=0)
        followers.append(
            replace(
                row,
                waits_for=waits[member.name],
                pending_waits=tuple(
                    name
                    for name in waits[member.name]
                    if name not in members or members[name].state not in _ENDED_STATES
                ),
                reason=None if hidden else member.reason,
                results_hidden=hidden,
                run_names=tuple(run.name for run in member.tries),
            )
        )
    return tuple(followers)


def _saved_follower(name: str, saved: BeadContribution) -> BeadFollower:
    return BeadFollower(
        name=name,
        state=saved.outcome.value,
        model=saved.model,
        started_at=saved.started_at,
        finished_at=saved.finished_at,
        tries=saved.tries,
        summary=saved.summary,
        refs=saved.refs,
        more_refs=saved.more_refs,
        saved=True,
    )


def _changed_after(
    saved: BeadContribution, changes: Iterable[BeadChange]
) -> tuple[str, ...]:
    """Return the changes that came after an agent of another machine ended."""
    ended = core_time.parse_local(saved.finished_at)
    return tuple(
        change.event_id
        for change in changes
        if ended is not None
        and role_must_read("follower", change)
        and change.event_id not in saved.unread
        and (changed := core_time.parse_local(change.timestamp)) is not None
        and changed > ended
    )


def _members(
    issue: Issue, readers: BeadFollowers, roots: Mapping[str, str]
) -> dict[str, _Member]:
    from sase.bead.changes.outlook import may_work_on, session_turns

    found = session_turns(set(roots)) or {}
    grouped: dict[str, list[_Try]] = {}
    for name, root in roots.items():
        turns = tuple(
            turn for turn in found.get(name, ()) if may_work_on(turn, issue.id)
        )
        grouped.setdefault(root, []).append(_Try(name, turns))
    records = dict(readers.records)
    members = {}
    for root, tries in grouped.items():
        # A try whose run is gone says nothing about when it ran.
        tries.sort(
            key=lambda run: (run.turns[0].timestamp if run.turns else "", run.name)
        )
        last = tries[-1]
        state, reason = _state(issue, last, records.get(last.name))
        members[root] = _Member(root, tuple(tries), state, reason)
    return members


def _state(issue: Issue, run: _Try, record: Any) -> tuple[FollowerState, str | None]:
    """Return what a try is doing now, and why it failed if it did."""
    from sase.bead._stranded_facts_members import member_facts
    from sase.bead.changes.outlook import agent_outlook

    if not run.turns:
        return "unknown", None
    last = run.turns[-1]
    if _was_stopped(last):
        return "stopped", None
    outlook = agent_outlook(issue, run.name, run.turns, record)
    match outlook.state:
        case "asking":
            return "asking", None
        case "elsewhere":
            return "elsewhere", None
        case "working" | "monitoring":
            return "working", None
        case "starting":
            started = any(
                turn.agent_meta is not None and turn.agent_meta.run_started_at
                for turn in run.turns
            )
            return "working" if started else "waiting", None
    facts = member_facts(last)
    match facts["lifecycle"]:
        case "asking":
            return "asking", None
        case "done":
            return "done", None
        case "stopped":
            return "stopped", None
        case "failed":
            error = None if last.done is None else last.done.error
            return "failed", _first_line(error)
    if facts["process_live"]:
        # It has declared its result and is only wrapping up.
        return "working", None
    return "failed", _DIED


def _was_stopped(turn: AgentArtifactRecordWire) -> bool:
    """Return whether somebody stopped the agent in *turn*, its latest one.

    A killed runner can be gone before it records how it ended.
    """
    from sase.agent._running_listing_common import record_is_live
    from sase.agent._user_kill_intent import has_user_kill_intent

    if turn.has_done_marker:
        return turn.done is not None and turn.done.outcome == "killed"
    return has_user_kill_intent(turn.artifact_dir) and not record_is_live(turn)


def _waits(
    members: Mapping[str, _Member], roots: Mapping[str, str]
) -> dict[str, tuple[str, ...]]:
    """Return the agents each member was launched to wait for."""
    from sase.axe.run_agent_wait_results import recorded_wait_targets

    by_dir = {
        Path(turn.artifact_dir).resolve(strict=False): member.name
        for member in members.values()
        for turn in member.turns
    }
    waits = {}
    for member in members.values():
        names: dict[str, None] = {}
        for turn in member.turns:
            for target in recorded_wait_targets(turn.artifact_dir):
                name = (
                    by_dir.get(target)
                    if isinstance(target, Path)
                    else _wait_name(target, roots)
                )
                if name is not None and name != member.name:
                    names[name] = None
        waits[member.name] = tuple(names)
    return waits


def _wait_name(target: str, roots: Mapping[str, str]) -> str:
    try:
        name = change_session_name(change_session_id(target))
    except Exception:  # noqa: BLE001 - show an unusual name as it was given.
        return target
    return roots.get(name, name)


def _reachable(start: str, waits: Mapping[str, Sequence[str]]) -> set[str]:
    seen = {start}
    pending = [start]
    while pending:
        for name in waits.get(pending.pop(), ()):
            if name not in seen:
                seen.add(name)
                pending.append(name)
    return seen


def _missed_changes(
    readers: BeadFollowers, changes: Sequence[BeadChange]
) -> dict[str, list[tuple[BeadChange, bool | None]]]:
    """Return the changes each agent has not read, and which came too late.

    ``None`` means that the agent never said it was finishing, so its record
    cannot tell.
    """
    finishing = {name for name, record in readers.records if record.has_cutoff}
    missed: dict[str, list[tuple[BeadChange, bool | None]]] = {}
    for change in changes:
        for delivery in readers.delivery_of(change).agents:
            if delivery.step == "read":
                continue
            late = delivery.step == "too_late" if delivery.agent in finishing else None
            missed.setdefault(delivery.agent, []).append((change, late))
    return missed


def _split_missed(
    missed: Iterable[tuple[BeadChange, bool | None]], finished_at: str | None
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split change IDs into those still unread and those that came too late.

    For an agent that was killed, only the times can tell.
    """
    ended = core_time.parse_local(finished_at)
    unread: list[str] = []
    too_late: list[str] = []
    for change, late in missed:
        if late is None:
            changed = core_time.parse_local(change.timestamp)
            late = ended is not None and changed is not None and changed > ended
        (too_late if late else unread).append(change.event_id)
    return tuple(unread), tuple(too_late)


def _started_at(member: _Member) -> str | None:
    for turn in member.turns:
        if turn.agent_meta is not None and turn.agent_meta.run_started_at:
            return _instant(turn.agent_meta.run_started_at)
    return None


def _finished_at(member: _Member) -> str | None:
    if member.state not in _ENDED_STATES:
        return None
    last = member.turns[-1]
    ended = None if last.done is None else last.done.finished_at
    stopped = None if last.agent_meta is None else last.agent_meta.stopped_at
    return _instant(ended) or _instant(stopped)


def _draft(member: _Member, bead_id: str) -> str | None:
    """Return the sentence the agent left, from its latest try that has one."""
    return read_contribution_draft(
        (turn.artifact_dir for turn in reversed(member.turns)), bead_id
    )


def _instant(value: str | float | None) -> str | None:
    moment = core_time.parse_local(value)
    return None if moment is None else moment.isoformat()


def _model(member: _Member) -> str | None:
    for turn in reversed(member.turns):
        if turn.agent_meta is not None and turn.agent_meta.model:
            return turn.agent_meta.model
    return None


def _refs(members: Iterable[_Member]) -> dict[str, list[str]]:
    """Return what each member produced, the latest try first."""
    from sase.axe.run_agent_wait_results import run_results

    tries = {member.name: tuple(reversed(member.tries)) for member in members}
    results = run_results(
        {
            run.name: [turn.artifact_dir for turn in run.turns]
            for runs in tries.values()
            for run in runs
        },
        warn=lambda problem: _logger.warning("Follower results: %s", problem),
    )
    return {
        name: list(
            dict.fromkeys(
                ref
                for run in runs
                if run.name in results
                for ref in _result_refs(results[run.name])
            )
        )
        for name, runs in tries.items()
    }


def _result_refs(result: Mapping[str, Any]) -> list[str]:
    """Return references to reports, then commits, then saved diffs.

    The commit that only stores a listed report is left out.
    """
    from sase.core.continuation_retention import CONTINUATION_PORTABLE_LABEL_PREFIX

    reports = [
        artifact
        for artifact in result["artifacts"]
        if artifact.get("explicit")
        and not str(artifact.get("label") or "").startswith(
            CONTINUATION_PORTABLE_LABEL_PREFIX
        )
    ]
    report_repos = {_sidecar_repo(artifact.get("source_path")) for artifact in reports}
    return [
        *(_report_ref(artifact) for artifact in reports),
        *(
            commit_ref(commit["repo"], commit["sha"])
            for commit in result["commits"]
            if commit["repo"] not in report_repos
        ),
        *(f"file:{_home_relative(diff['path'])}" for diff in result["diffs"]),
    ]


def _report_ref(artifact: Mapping[str, Any]) -> str:
    """Prefer the label an agent registered, such as ``research:202612/x.md``."""
    label = str(artifact.get("label") or "").strip()
    return label if _REF_RE.fullmatch(label) else str(artifact["ref"])


def commit_ref(repo: str, sha: str) -> str:
    """Return the reference to one commit, as a contribution lists it."""
    short = sha[:_SHA_CHARS]
    # The host calls the project's own repository "main".
    return f"stitch:{short}" if repo in {"", "main"} else f"stitch:{repo}@{short}"


def _sidecar_repo(source_path: object) -> str | None:
    """Return the sidecar repository a report was written in, if any."""
    if not isinstance(source_path, str):
        return None
    _, found, inside = source_path.rpartition("/sase/repos/")
    return inside.partition("/")[0] if found else None


def _home_relative(path: str) -> str:
    try:
        return f"~/{Path(path).relative_to(Path.home())}"
    except ValueError:
        return path


def _first_line(text: str | None) -> str | None:
    line = next(
        (line.strip() for line in (text or "").splitlines() if line.strip()), ""
    )
    if len(line) > _MAX_REASON_CHARS:
        line = f"{line[: _MAX_REASON_CHARS - 1].rstrip()}…"
    return line or None


def _change_labels(
    changes: Sequence[BeadChange], notes: Sequence[BeadNote]
) -> dict[str, str]:
    """Name each change the way the bead shows it."""
    added = {note.id: f"note {number}" for number, note in enumerate(notes, 1)}
    edited = {
        note.edited_at: f"the edit of note {number}"
        for number, note in enumerate(notes, 1)
        if note.edited_at
    }
    labels = {}
    for change in changes:
        match change.kind:
            case "note_added":
                label = added.get(change.event_id, "a removed note")
            case "note_edited":
                label = edited.get(change.timestamp, "a note edit")
            case "note_removed":
                label = "a note removal"
            case "fields_edited":
                fields = ", ".join(change.fields).replace("_", " ") or "text"
                label = f"the {fields} edit"
            case "closed":
                label = "the close"
            case "canceled":
                label = "the cancel"
            case "reopened":
                label = "the reopening"
            case _:
                label = "a change"
        labels[change.event_id] = label
    return labels


__all__ = [
    "BeadFollower",
    "BeadFollowerView",
    "FollowerState",
    "bead_owner_name",
    "commit_ref",
    "load_followers",
    "unsaved_contributions",
]
