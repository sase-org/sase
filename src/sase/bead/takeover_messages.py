"""What people and agents read when one agent wants another agent's bead."""

from __future__ import annotations

import json
import math
from collections.abc import Iterable
from pathlib import Path
from shlex import quote
from typing import Any

from sase.bead.stranded_presentation import stranded_cause_sentence
from sase.bead.takeover import BeadTakeoverCheck, session_of

_DOING = {
    "running": "is working on it",
    "finalizing": "is finishing its turn",
    "gate": "is waiting for you to answer its gate",
    "monitor": "is waiting for its command to end",
    "asking": "is waiting for your answer",
    "waiting": "is waiting to start",
    "queued": "is queued to start",
    "handoff": "is handing its work to the next agent",
    "recovery": "is being recovered",
    "relaunch": "is being relaunched",
}
#: These go on without an agent process that could be stopped.
_BETWEEN_AGENTS = frozenset({"handoff", "recovery", "relaunch"})


def refusal_message(check: BeadTakeoverCheck, project: str) -> str:
    """Say why nothing was started, and which command comes next."""
    why, *next_steps = _refusal(check, project)
    return "\n".join(
        [f"Nothing was started for bead {check.issue.id}: {why}.", *next_steps]
    )


def _refusal(check: BeadTakeoverCheck, project: str) -> list[str]:
    bead_id = check.issue.id
    decision = check.decision
    owner = decision.earlier_owner or "another agent"
    holder = decision.holder or owner
    match decision.reason:
        case "bead_closed":
            return [
                "it is already closed",
                f"Read it with: sase bead show {bead_id}",
            ]
        case "owned":
            return _held_by_live_agent(holder, decision.holder_kind or "running")
        case "delegated":
            return [
                f"{owner} passed it on to {holder}, which is still open",
                f"Look at that work with: sase bead show {holder}",
            ]
        case "blocked":
            leaf = decision.blocked_by[0] if decision.blocked_by else holder
            return [
                f"it is waiting for {leaf}, and nothing resumes that one",
                f"Continue there first: sase bead show {leaf}",
            ]
        case "settling":
            left = decision.settle_remaining_seconds
            wait = "in two minutes" if left is None else f"in {_seconds(left)}"
            return [
                f"{holder} ended less than two minutes ago, "
                "and something may still resume it",
                f"Try again {wait}.",
            ]
        case "remote_owner":
            where = check.owner_machine or "another machine"
            return [
                f"{owner} ran on {where}, so this machine cannot tell "
                "whether it has ended",
                f"Check it there with: sase agent show {owner}",
                *_release(bead_id),
            ]
        case "completion_failed" | "close_failed":
            return _unfinished_close(check, project)
        case _:
            return [
                f"it is assigned to {owner}, and nothing here proves "
                "that this agent has ended",
                f"Look for it with: sase agent show {owner}",
                *_release(bead_id),
            ]


def _held_by_live_agent(holder: str, kind: str) -> list[str]:
    from sase.agent.hijack.core import agent_hijack_provenance
    from sase.reboot.status import resume_command

    parked = _parked_record(holder, kind)
    if parked is not None:
        give_up = f"Or give it up with: sase agent recover {holder} -a dismiss"
        if agent_hijack_provenance(parked)["held_by"] == "reboot":
            return [
                f"a restart paused {holder}, and it is parked with its work",
                f"Continue it with: {resume_command(holder)}",
                give_up,
            ]
        return [
            f"{holder} was hijacked and is parked with its work",
            f"Choose how it goes on with: sase agent recover {holder}",
            give_up,
        ]
    doing = _DOING.get(kind, "still has it")
    if kind in _BETWEEN_AGENTS:
        return [
            f"{holder} {doing}",
            f"Look at it with: sase agent show {holder}",
        ]
    return [
        f"{holder} {doing}",
        f"To stop it first: sase agent kill -n {holder}",
        "Then try again two minutes later.",
    ]


def _parked_record(holder: str, kind: str) -> dict[str, Any] | None:
    """Return the pause of *holder* if it waits for the user's choice."""
    from sase.agent.hijack.custody import held_record_for_agent

    if kind not in {"asking", "recovery"}:
        return None
    record = held_record_for_agent(holder)
    if record is None:
        return None
    # A pending hijack counts as a recovery even before anybody has chosen one.
    if kind == "asking" or record.get("state") != "resolving":
        return record
    return None


def _release(bead_id: str) -> list[str]:
    return [f"Once it has ended, release the bead with: sase bead open {bead_id}"]


def _unfinished_close(check: BeadTakeoverCheck, project: str) -> list[str]:
    """Name the turn whose close failed, its work, and the two ways on."""
    from sase.project_tags.tags import project_tag_for

    issue = check.issue
    failure = issue.completion_failure
    turn = check.decision.holder or check.decision.earlier_owner or "its last turn"
    if failure is not None:
        work = [
            *_readable(failure.evidence_locations),
            *_saved_work(failure.artifact_dir),
        ] or [_short(failure.artifact_dir)]
    else:
        work = _saved_work_of(check)
    session = session_of(turn) or issue.assignee.strip() or turn
    prompt = (
        f"%id(@, session={session}, bead={issue.id}) #fork:{turn} "
        "Finish this bead from the work your last turn left, then close it."
    )
    tag = project_tag_for(project)
    if tag.startswith(("+", "#")):
        prompt = f"{tag} {prompt}"
    return [
        f"{turn} finished its work on it, but the work could not be "
        "committed and the bead could not be closed",
        *(f"Its work is in: {place}" for place in dict.fromkeys(work) if place),
        f"To finish that work: sase run {quote(prompt)}",
        "To give that work up, run this and try again: "
        f"sase bead update {issue.id} -s in_progress -a ''",
    ]


def takeover_note(check: BeadTakeoverCheck, new_agent: str) -> str:
    """Return the note that the bead keeps about this takeover."""
    return (
        f"BEAD TAKEOVER: {new_agent} took this bead over from "
        f"{check.decision.earlier_owner} ({_cause(check)}). {_work_sentence(check)}"
    )


def takeover_notice(check: BeadTakeoverCheck) -> str:
    """Tell the new agent whose bead it has, at the top of its prompt."""
    bead_id = check.issue.id
    turn = (check.verdict and check.verdict.last_turn) or check.decision.earlier_owner
    return (
        f"Host notice: you have taken bead `{bead_id}` over from "
        f"`{check.decision.earlier_owner}` ({_cause(check)}). "
        f"{_work_sentence(check)} See what that agent did with "
        f"`sase agent show {turn}` and `git log --grep {bead_id}`, and read the "
        "bead's notes, before you do any of it again."
    )


def _cause(check: BeadTakeoverCheck) -> str:
    if check.verdict is None:
        return "nothing resumes it"
    return stranded_cause_sentence(check.verdict)


def _work_sentence(check: BeadTakeoverCheck) -> str:
    places = _saved_work_of(check)
    if not places:
        return "No saved work of that agent was found."
    return f"Its saved work: {'; '.join(places)}."


def _saved_work_of(check: BeadTakeoverCheck) -> list[str]:
    turn_dir = check.verdict and check.verdict.last_turn_artifact_dir
    return _saved_work(turn_dir) if turn_dir else []


def _saved_work(turn_dir: str) -> list[str]:
    """Return where the uncommitted work of the turn in *turn_dir* is kept."""
    from sase.agent.bead_stop.saved_work import read_saved_work
    from sase.workspace_provider.retention_record import (
        read_workspace_retention_record,
    )

    places: list[str] = []
    stopped = read_saved_work(turn_dir)
    if stopped is not None:
        places += [f"{repo.repo}: {_short(repo.ref)}" for repo in stopped.repos]
    kept = read_workspace_retention_record(turn_dir)
    if kept is not None:
        if kept.unresolved and kept.workspace_dir:
            places.append(_short(kept.workspace_dir))
        places += _readable(kept.snapshot_paths)
    try:
        done = json.loads((Path(turn_dir) / "done.json").read_text(encoding="utf-8"))
        diff = done.get("diff_path")
    except (OSError, ValueError, AttributeError):
        diff = None
    if isinstance(diff, str) and diff and Path(diff).expanduser().is_file():
        places.append(_short(diff))
    return list(dict.fromkeys(places))


def _readable(paths: Iterable[str]) -> list[str]:
    return [_short(path) for path in paths if path]


def _short(path: str) -> str:
    home = str(Path.home())
    return f"~{path[len(home) :]}" if path.startswith(f"{home}/") else path


def _seconds(value: float) -> str:
    count = max(1, math.ceil(value))
    return "1 second" if count == 1 else f"{count} seconds"


__all__ = ["refusal_message", "takeover_note", "takeover_notice"]
