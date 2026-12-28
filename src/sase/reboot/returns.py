"""What the restart record says about an agent that is on its way back.

Agents come back in three ways: :mod:`sase.reboot.replay` starts one again in its
place, :mod:`sase.reboot.successor` continues paused work and
:mod:`sase.reboot.handover` hands a watched command over to its
follow-up agent. All go through the same states, and all can be interrupted
anywhere. Only what is saved here decides which launch counts.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from sase.reboot.errors import RebootStateMoved
from sase.reboot.facts import JudgedTurn
from sase.reboot.state import RebootState
from sase.reboot.store import RebootStore

#: How often an agent is launched before that is left to the user.
_MAX_LAUNCHES = 3
#: The verdicts of the core that bring an agent back by itself.
_WAYS_BACK = frozenset({"start", "hand_over"})

#: ``back``: it runs again, or did and has finished. ``starting``: its launch is
#: under way, so settle it later. ``not_started``: the launch failed and may be
#: repeated. ``deferred``: it could not be launched right now. ``left``: it does
#: not start by itself, or not any more.
type ReturnOutcome = Literal["back", "starting", "not_started", "deferred", "left"]


@dataclass(frozen=True, slots=True)
class ReturnResult:
    """What became of one agent."""

    turn_dir: str
    outcome: ReturnOutcome
    note: str = ""
    """What went wrong or is in the way, in words."""


@dataclass(frozen=True, slots=True)
class Fate:
    """What can be proved about one launch.

    ``open``: it is under way. ``back``: its runner owns the turn, or did until
    it ended. ``never``: it started nothing and never will. ``unclear``: it was
    taken up, or may have been, and nothing says how that went.
    """

    kind: Literal["open", "back", "never", "unclear"]
    note: str = ""
    in_turn: bool = False
    """The turn names the launched process, so its files say how far it got."""


def row_of(state: RebootState | None, key: str) -> Mapping[str, Any]:
    """Return what the newest restart says about an agent, empty if nothing."""
    if state is None or state.record is None:
        return {}
    row: Mapping[str, Any] = state.record["agents"].get(key) or {}
    return row


def is_due(row: Mapping[str, Any]) -> bool:
    """Return whether an agent may be started now."""
    return row.get("state") == "pending" and (
        row.get("how") in _WAYS_BACK
        or (row.get("how") == "continue" and bool(row.get("hold")))
    )


def is_starting(row: Mapping[str, Any], how: str | None = None) -> bool:
    """Return whether an agent is being started, and in the way *how* if given."""
    return row.get("state") == "starting" and how in (None, row.get("how"))


def standing_of(row: Mapping[str, Any]) -> ReturnOutcome:
    """Return what the restart record says about an agent already."""
    if is_due(row):
        return "not_started"
    if row.get("state") == "back":
        return "back"
    return "starting" if is_starting(row) else "left"


def _restart_id_of(state: RebootState) -> str | None:
    return None if state.record is None else state.record["restart_id"]


def save_start(
    store: RebootStore, state: RebootState, key: str, launch_id: str
) -> bool:
    """Make this launch the one that counts, unless another process was faster."""
    with store.change(_restart_id_of(state)) as change:
        if not is_due(row_of(change.state, key)):
            return False
        change.advance([_event("agent_starting", key, launch_id=launch_id)])
    return True


def save_fate(
    store: RebootStore,
    state: RebootState,
    key: str,
    launch_id: str,
    fate: Fate,
    *,
    failed_hijack: Mapping[str, Any] | None = None,
) -> ReturnResult:
    """Save what became of a launch, unless another process did so already."""
    if fate.kind == "open":
        return ReturnResult(key, "starting", fate.note)
    try:
        with store.change(_restart_id_of(state), launches={key: launch_id}) as change:
            row = row_of(change.state, key)
            if not is_starting(row):
                raise RebootStateMoved("another process settled the launch")
            event, outcome, note = _answer(fate, row["launches"])
            facts = {"note": note} if note else {}
            answer: dict[str, Any] = _event(event, key, launch_id=launch_id, **facts)
            if event == "agent_not_started" and failed_hijack is not None:
                answer["hijack"] = dict(failed_hijack)
            change.advance([answer])
    except RebootStateMoved as error:
        return ReturnResult(key, standing_of(row_of(store.read(), key)), str(error))
    return ReturnResult(key, outcome, note)


def _answer(fate: Fate, launches: int) -> tuple[str, ReturnOutcome, str]:
    """Return what the restart record and the caller hear about a launch."""
    if fate.kind == "back":
        return "agent_back", "back", ""
    if fate.kind == "never" and launches < _MAX_LAUNCHES:
        return "agent_not_started", "not_started", fate.note
    note = fate.note
    if fate.kind == "never":
        note = f"it could not be started {launches} times: {note}"
    return "agent_unclear", "left", note


def leave(
    store: RebootStore, state: RebootState, judged: JudgedTurn, *, note: str = ""
) -> ReturnResult:
    """Save that the agent does not start after all."""
    key = judged.turn.turn_dir
    events = [judged.decision]
    if note:
        events.insert(0, _event("agent_deferred", key, note=note))
    with store.change(_restart_id_of(state)) as change:
        if is_due(row_of(change.state, key)):
            change.advance(events)
    return ReturnResult(key, "left", note or judged.verdict["text"])


def decide_again(
    store: RebootStore,
    state: RebootState,
    launch_id: str,
    judged: JudgedTurn,
    *,
    note: str,
) -> ReturnResult:
    """Save a new decision about an agent that was being launched when the machine
    went down."""
    key = judged.turn.turn_dir
    try:
        with store.change(_restart_id_of(state)) as change:
            carried = change.state.carried.get(key)
            if carried is None or carried.agent.get("launch_id") != launch_id:
                raise RebootStateMoved("another process settled the launch")
            change.advance([judged.decision], turns=[judged.turn])
    except RebootStateMoved as error:
        return ReturnResult(key, standing_of(row_of(store.read(), key)), str(error))
    starts = judged.verdict["verdict"] in _WAYS_BACK
    return ReturnResult(key, "not_started" if starts else "left", note)


def defer(store: RebootStore, state: RebootState, key: str, note: str) -> ReturnResult:
    """Save why an agent cannot be started right now."""
    with store.change(_restart_id_of(state)) as change:
        if is_due(row_of(change.state, key)):
            change.advance([_event("agent_deferred", key, note=note)])
    return ReturnResult(key, "deferred", note)


def _event(name: str, key: str, **facts: str) -> dict[str, str]:
    return {"event": name, "key": key, **facts}


__all__ = [
    "Fate",
    "ReturnOutcome",
    "ReturnResult",
    "decide_again",
    "defer",
    "is_due",
    "is_starting",
    "leave",
    "row_of",
    "save_fate",
    "save_start",
    "standing_of",
]
