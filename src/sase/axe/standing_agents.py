"""How the agents of one run stand: still at work, or how they ended.

A job run knows only the first turn of each agent it launched. An agent can go
on in later turns, after a monitor, a gate or a restart of the machine, and the
run lasts until the last one is over. So this looks at the turns themselves.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from sase.core.time import get_timezone

from ._chop_lifecycle_types import AgentCompletion

if TYPE_CHECKING:
    from sase.agent.bead_stop.report import LandedCommit
    from sase.agent.bead_stop.turn_facts import TurnFacts

#: ``unstarted``: no agent ever ran.
type RunEnd = Literal["completed", "interrupted", "unstarted"]

#: A turn that hands over to another one ends a moment before that one shows up.
_QUIET_SECONDS = 120.0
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


def look_at_agents(project: str, run_id: str, started_at: str) -> RunAgents:
    """Return how the agents stand that job run *run_id* launched in *project*."""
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
        turns = hand_over_shared_processes(turn for turn in read if turn is not None)
        commits = unique_commits(
            commit
            for turn in turns
            for commit in landed_commits(
                turn.identity.artifacts_dir, turn.meta, markers.project
            )
        )
    except (OSError, TurnUnreadableError, ValueError) as exc:
        return RunAgents(gap=str(exc))
    working = [turn for turn in turns if _is_working(turn)]
    started = any(turn.meta.get("run_started_at") for turn in turns)
    if working or booting:
        waits = tuple(f"{turn.name} waits for {_wait_of(turn)}" for turn in working)
        return RunAgents(working=True, started=started, waits=() if started else waits)
    endings, end = _endings(turns)
    return RunAgents(started=started, end=end, commits=commits, endings=endings)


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


def _is_working(turn: TurnFacts) -> bool:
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
    marker = directory / ("agent_meta.json" if turn.done is None else "done.json")
    try:
        return time.time() - marker.stat().st_mtime < _QUIET_SECONDS
    except OSError:
        return False


def _endings(turns: list[TurnFacts]) -> tuple[dict[str, AgentCompletion], RunEnd]:
    """Return how each agent ended, and what that makes of the whole run.

    An agent that says it failed had its chance. One that vanished did not.
    """
    last: dict[str, TurnFacts] = {}
    for turn in sorted(turns, key=lambda turn: turn.identity.timestamp):
        last[_session(turn)] = turn
    endings = {}
    failed = interrupted = False
    for turn in turns:
        final = last[_session(turn)]
        outcome = str((final.done or {}).get("outcome") or "")
        retried = bool((final.done or {}).get("retried_as_timestamp"))
        finished = outcome in _FINISHED or (outcome == "failed" and retried)
        reported = outcome == "failed" and bool(final.meta.get("run_started_at"))
        failed = failed or (reported and not retried)
        interrupted = interrupted or not (finished or reported)
        endings[turn.identity.artifacts_dir] = AgentCompletion(
            terminal=True,
            succeeded=finished and not final.hijacked,
            detail=f"agent {final.name} ended as {outcome or 'interrupted'}",
        )
    if not turns:
        return endings, "unstarted"
    return endings, "interrupted" if interrupted and not failed else "completed"


def _session(turn: TurnFacts) -> str:
    return str(turn.meta.get("agent_session") or turn.name)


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


__all__ = ["RunAgents", "RunEnd", "look_at_agents", "queued_launches"]
