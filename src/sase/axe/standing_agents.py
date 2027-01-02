"""How the agents of one run stand: still at work, or how they ended.

A job run knows only the first turn of each agent it launched. An agent can go
on in later turns, after a monitor, a gate or a restart of the machine, and the
run lasts until the last one is over. So this looks at the turns themselves.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from sase.core.time import get_timezone, parse_local

from ._chop_lifecycle_types import AgentCompletion

if TYPE_CHECKING:
    from sase.agent.bead_stop.report import LandedCommit
    from sase.agent.bead_stop.turn_facts import TurnFacts
    from sase.bead.model import BeadContribution

#: ``unstarted``: no agent ever ran.
type RunEnd = Literal["completed", "interrupted", "unstarted"]
type AgentEnd = Literal["finished", "failed", "interrupted"]

#: A turn that hands over to another one ends a moment before that one shows up.
QUIET_SECONDS = 120.0
#: How far before its job run a turn may seem to have started. Turn directories
#: are named by local time, which goes back an hour once a year.
_START_SLACK = timedelta(hours=1)

_FINISHED = frozenset(
    {
        "completed",
        "epic_approved",
        "gated",
        "monitored",
        "noop",
        "plan_committed",
        "plan_rejected",
    }
)


@dataclass(frozen=True)
class RunAgent:
    """One agent of a run. Its later turns and its retries belong to it."""

    name: str
    """The full name of its first try."""

    turns: tuple[TurnFacts, ...]
    """All its turns, oldest first. The last one says how it ended."""

    tries: int = 1
    working: bool = False

    saved: BeadContribution | None = None
    """What its bead says about it, if nothing on this machine does."""

    @property
    def final(self) -> TurnFacts:
        return self.turns[-1]

    @property
    def outcome(self) -> str:
        """Return the last turn's outcome, or nothing when its files have none."""
        return str((self.final.done or {}).get("outcome") or "")

    @property
    def end(self) -> AgentEnd:
        """An agent that replied and then failed had its chance.

        One that vanished, or failed before its first reply, did not.
        """
        if self.saved is not None:
            return saved_end(self.saved)
        retried = bool((self.final.done or {}).get("retried_as_timestamp"))
        if self.outcome in _FINISHED or (self.outcome == "failed" and retried):
            return "finished"
        started = self.final.meta.get("run_started_at")
        if self.outcome == "failed" and started and self.replied:
            return "failed"
        return "interrupted"

    @property
    def replied(self) -> bool:
        """Return whether its provider ever wrote a word or used a tool."""
        return any(_has_reply(Path(turn.identity.artifacts_dir)) for turn in self.turns)


@dataclass(frozen=True)
class RunAgents:
    """One look at the agents of a run."""

    working: bool = False
    """One of them still works, waits, or comes back after a restart."""

    started: bool = False
    """One of them got past its waits and its place in the queue."""

    end: RunEnd = "unstarted"
    waits: tuple[str, ...] = ()
    """What those that never started wait for."""

    commits: tuple[LandedCommit, ...] = ()
    gap: str = ""
    """Why this look may be wrong. Then nothing else in it counts."""

    endings: Mapping[str, AgentCompletion] | None = None
    """How each agent ended, by the directory of each of its turns."""

    agents: tuple[RunAgent, ...] = ()
    """Every agent that has a turn here."""

    booting: bool = False
    """A new turn has not said yet which agent it belongs to."""


def _has_reply(turn: Path) -> bool:
    # A retry in the same turn moves the reply of the earlier try away.
    replies = [
        turn / "live_reply.md",
        turn / "tool_calls.jsonl",
        *turn.glob("attempts/*/live_reply.md"),
    ]
    for path in replies:
        try:
            if path.stat().st_size:
                return True
        except OSError:
            continue
    return False


def look_at_agents(
    project: str, run_id: str, started_at: str, *, archived: bool = False
) -> RunAgents:
    """Return how the agents stand that job run *run_id* launched in *project*.

    *archived* also asks the archive of dismissed agents how they ended.
    """
    from sase.agent.bead_stop.commits import landed_commits
    from sase.agent.bead_stop.report import unique_commits
    from sase.agent.bead_stop.turn_facts import (
        ProjectMarkers,
        TurnUnreadableError,
        hand_over_shared_processes,
        read_turn,
    )

    metas, booting = _turns_of(project, run_id, started_at)
    try:
        markers = ProjectMarkers(project)
        read = [read_turn(path, markers) for path in metas]
        turns = hand_over_shared_processes(
            _with_kept_ending(turn, archived) for turn in read if turn is not None
        )
        commits = unique_commits(
            commit
            for turn in turns
            for commit in landed_commits(
                turn.identity.artifacts_dir, turn.meta, markers.project
            )
        )
    except (OSError, TurnUnreadableError, ValueError) as exc:
        return RunAgents(gap=str(exc))
    agents = _group(turns)
    started = any(turn.meta.get("run_started_at") for turn in turns)
    if booting or any(agent.working for agent in agents):
        waits = tuple(
            f"{turn.name} waits for {_wait_of(turn)}"
            for turn in turns
            if _is_working(turn)
        )
        return RunAgents(
            working=True,
            started=started,
            waits=() if started else waits,
            agents=agents,
            booting=booting,
        )
    agents = tuple(_with_saved_ending(project, agent) for agent in agents)
    return RunAgents(
        started=started,
        end=end_of_all(agent.end for agent in agents),
        commits=commits,
        endings=_endings(agents),
        agents=agents,
    )


def queued_launches(project: str, bead_id: str) -> tuple[str, ...]:
    """Return the agents of run *bead_id* that have no turn yet, and why."""
    from sase.agent.bead_stop.launches import read_launches
    from sase.agent.bead_stop.scope import BeadScopeError, load_bead_scope

    try:
        scope = load_bead_scope(project, [bead_id], descend=False)
    except BeadScopeError:
        return ()
    return tuple(
        f"{launch.name}: {launch.standing}"
        for launch in read_launches(scope).launches
        if not launch.settled
    )


def _turns_of(
    project: str, run_id: str, started_at: str
) -> tuple[dict[str, dict[str, Any]], bool]:
    """Return the turns of a job run, and whether a new one may be another.

    The first turn of an agent names the job run. Every later one shares its
    session, its launch bead, or is the retry that it names.
    """
    from sase.agent.bead_stop.discovery import turn_dirs
    from sase.agent.bead_stop.turn_facts import is_booting_dir

    since = datetime.fromisoformat(started_at).astimezone(get_timezone()) - _START_SLACK
    first = since.strftime("%Y%m%d%H%M%S")
    texts: dict[str, bytes] = {}
    booting = False
    for path in turn_dirs(project):
        if Path(path).name < first:
            continue
        try:
            texts[path] = Path(path, "agent_meta.json").read_bytes()
        except FileNotFoundError:
            booting = booting or is_booting_dir(path)
    found: dict[str, dict[str, Any]] = {}
    wanted = {run_id}
    # A plain search first, because parsing every turn of a day takes seconds.
    while True:
        needles = [json.dumps(name).encode() for name in wanted]
        new = {
            path: _parse(text)
            for path, text in texts.items()
            if path not in found
            and (Path(path).name in wanted or any(name in text for name in needles))
        }
        new = {path: meta for path, meta in new.items() if _links(path, meta) & wanted}
        if not new:
            return found, booting
        for path, meta in new.items():
            found[path] = meta
            wanted |= _links(path, meta) | _retry_of(path)


def _links(path: str, meta: Mapping[str, Any]) -> set[str]:
    """Return the names that tie a turn to other turns of the same run."""
    names = (
        meta.get("chop_run_id"),
        meta.get("agent_session") or meta.get("name"),
        meta.get("launch_bead_id"),
        Path(path).name,
    )
    return {name for name in names if isinstance(name, str) and name}


def _retry_of(path: str) -> set[str]:
    from sase.agent.cut_off import read_meta

    retry = read_meta(path, "done.json").get("retried_as_timestamp")
    return {retry} if isinstance(retry, str) and retry else set()


def _parse(text: bytes) -> dict[str, Any]:
    try:
        meta = json.loads(text)
    except ValueError:
        return {}
    return meta if isinstance(meta, dict) else {}


def _with_kept_ending(turn: TurnFacts, archived: bool) -> TurnFacts:
    """Add how a dismissed turn ended, which its ``done.json`` no longer says."""
    from sase.agent.ending_marker import read_archived_ending, read_ending

    if turn.done is not None:
        return turn
    ending = read_ending(turn.identity.artifacts_dir, turn.meta)
    if ending is None and archived:
        ending = read_archived_ending(turn.identity.artifacts_dir, turn.meta)
    if ending is None:
        return turn
    # A queued agent that was killed can leave its wait behind.
    member = turn.identity.gate_id or turn.identity.monitor_id
    over = turn.settled or not (turn.alive or member)
    return replace(turn, done=ending, settled=over)


def _is_working(turn: TurnFacts) -> bool:
    from sase.agent.ending_marker import ENDING_MARKER
    from sase.reboot.claims import RestartClaims

    if turn.hijacked:
        # A person goes on with it, and no job waits for that.
        return False
    if not turn.settled:
        return True
    directory = Path(turn.identity.artifacts_dir)
    if turn.done is None and not turn.meta.get("stopped_at"):
        # Only what comes back by itself counts, not what a person may resume.
        process = turn.identity.process_identity or ""
        if RestartClaims().owner(directory, process) == "restart":
            return True
    if turn.done is None:
        names = ["agent_meta.json"]
    else:
        names = ["done.json", ENDING_MARKER]
    for name in names:
        try:
            return time.time() - (directory / name).stat().st_mtime < QUIET_SECONDS
        except OSError:
            continue
    return False


def _group(turns: Iterable[TurnFacts]) -> tuple[RunAgent, ...]:
    """Put the turns of each agent together, and its retries with them."""
    from sase.bead.changes.followers import first_try
    from sase.bead.changes.session import change_session_id

    sessions: dict[str, list[TurnFacts]] = {}
    for turn in sorted(turns, key=lambda turn: turn.identity.timestamp):
        session = str(turn.meta.get("agent_session") or turn.name)
        sessions.setdefault(session, []).append(turn)
    tries: dict[str, list[str]] = {}
    for session in sessions:
        tries.setdefault(first_try(session, sessions), []).append(session)
    agents = []
    for name, names in tries.items():
        own = [turn for session in names for turn in sessions[session]]
        own.sort(key=lambda turn: turn.identity.timestamp)
        agents.append(
            RunAgent(
                name=change_session_id(name),
                turns=tuple(own),
                tries=len(names),
                working=any(map(_is_working, own)),
            )
        )
    return tuple(agents)


def _with_saved_ending(project: str, agent: RunAgent) -> RunAgent:
    """Ask the agent's bead how it ended, if its own files don't say."""
    if agent.outcome or agent.final.hijacked:
        return agent
    bead_id = agent.final.meta.get("launch_bead_id")
    if not isinstance(bead_id, str) or not bead_id:
        return agent
    from sase.bead.store_locator import canonical_beads_dir_for_project
    from sase.core.bead_read_facade import show

    try:
        beads_dir = canonical_beads_dir_for_project(project)
        contributions = show(beads_dir, bead_id).contributions if beads_dir else []
    except (KeyError, OSError, RuntimeError, ValueError):
        return agent
    saved = next((item for item in contributions if item.agent == agent.name), None)
    started = parse_local(agent.final.meta.get("run_started_at"))
    ended = parse_local(saved.finished_at) if saved else None
    if started is not None and ended is not None and ended < started:
        # The agent went on after that, and nobody knows how it ended then.
        return agent
    return replace(agent, saved=saved)


def saved_end(saved: BeadContribution) -> AgentEnd:
    """Return how an agent ended that only its bead still knows.

    Without a cause, one that vanished was saved as failed and without an end.
    """
    from sase.bead.model import ContributionOutcome

    from .standing_causes import is_interruption

    if is_interruption(saved):
        return "interrupted"
    if saved.outcome is ContributionOutcome.DONE:
        return "finished"
    failed = saved.outcome is ContributionOutcome.FAILED
    if failed and saved.started_at and saved.finished_at:
        return "failed"
    return "interrupted"


def end_of_all(ends: Iterable[AgentEnd]) -> RunEnd:
    """Return what the ends of its agents make of a whole run."""
    found = set(ends)
    if not found:
        return "unstarted"
    interrupted = "interrupted" in found and "failed" not in found
    return "interrupted" if interrupted else "completed"


def _endings(agents: Iterable[RunAgent]) -> dict[str, AgentCompletion]:
    """Return how each agent ended, by the directory of each of its turns."""
    endings: dict[str, AgentCompletion] = {}
    for agent in agents:
        says = agent.outcome or (agent.saved.outcome.value if agent.saved else "")
        ending = AgentCompletion(
            terminal=True,
            succeeded=agent.end == "finished" and not agent.final.hijacked,
            detail=f"agent {agent.final.name} ended as {says or 'interrupted'}",
        )
        endings |= {turn.identity.artifacts_dir: ending for turn in agent.turns}
    return endings


def _wait_of(turn: TurnFacts) -> str:
    """Say in a few words what keeps an agent from starting."""
    from sase.agent.cut_off import read_meta

    if turn.state == "queued":
        return "a free runner slot"
    waiting = read_meta(turn.identity.artifacts_dir, "waiting.json")
    names = [
        name
        for field_name in ("waiting_for", "wait_for_beads", "wait_for_hoods")
        for name in waiting.get(field_name) or []
        if isinstance(name, str)
    ]
    if names:
        return ", ".join(dict.fromkeys(names))
    return str(turn.meta.get("wait_until") or "its start")


__all__ = [
    "QUIET_SECONDS",
    "RunAgent",
    "RunAgents",
    "RunEnd",
    "end_of_all",
    "look_at_agents",
    "queued_launches",
    "saved_end",
]
