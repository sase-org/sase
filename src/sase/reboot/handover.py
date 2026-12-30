"""Hand the commands that a restart cut off over to their follow-up agents.

:func:`hand_over_command` starts one such agent. :func:`settle_hand_overs` finds
out what became of the ones that an earlier process began to start. The delivery
receipts of the monitor make sure that a command is handed over only once, also
if a person runs ``sase monitor resume`` at the same time.

A receipt is written a while after the start is saved. One lock per host keeps
another recovery pass from settling a hand-over in between, when nothing proves
yet that it goes on. It is free again as soon as its process is gone, so what is
unsettled then was interrupted.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Literal
from uuid import uuid4

from sase.notification_gates.durability import file_lock
from sase.notification_gates.models import GateError
from sase.reboot.facts import judge_turns
from sase.reboot.returns import (
    Fate,
    ReturnResult,
    decide_again,
    is_due,
    is_starting,
    leave,
    row_of,
    save_fate,
    save_start,
    standing_of,
)
from sase.reboot.state import RebootState, Turn
from sase.reboot.store import RebootStore

_log = logging.getLogger(__name__)

_ELSEWHERE = "another process does it"


def hand_over_command(store: RebootStore, turn_dir: str) -> ReturnResult:
    """Start the follow-up agent of the command that *turn_dir* watched.

    Everything about the command is read again first. If nobody must start any
    more, that decision is saved instead. Raises
    :class:`~sase.reboot.errors.RebootStoreError` if the saved state is of no
    use. A hand-over that was begun by then can still be settled.
    """
    with _only_here(store) as ours:
        if ours:
            return _hand_over(store, turn_dir)
    return ReturnResult(
        turn_dir, standing_of(row_of(store.read(), turn_dir)), _ELSEWHERE
    )


def _hand_over(store: RebootStore, turn_dir: str) -> ReturnResult:
    state = store.read()
    row = row_of(state, turn_dir)
    if state is None or not is_due(row) or row.get("how") != "hand_over":
        return ReturnResult(turn_dir, standing_of(row), "no hand-over is due")
    (judged,) = judge_turns(state, [state.turns[turn_dir]])
    if judged.verdict["verdict"] != "hand_over":
        return leave(store, state, judged)
    launch_id = f"hand-over-{uuid4().hex}"
    if not save_start(store, state, turn_dir, launch_id):
        return ReturnResult(turn_dir, "starting", _ELSEWHERE)
    return save_fate(store, state, turn_dir, launch_id, _start_agent(judged.turn))


def settle_hand_overs(store: RebootStore) -> list[ReturnResult]:
    """Find out what became of every hand-over that is not settled.

    This includes those from before the machine went down again. A command whose
    follow-up agent never started gets a new decision then. While another process
    hands a command over, this settles nothing and leaves it to the next pass.
    """
    with _only_here(store) as ours:
        return _settle_all(store) if ours else []


def _settle_all(store: RebootStore) -> list[ReturnResult]:
    state = store.read()
    if state is None:
        return []
    agents = {} if state.record is None else state.record["agents"]
    results = [
        save_fate(store, state, key, row["launch_id"], _fate_of(state.turns[key]))
        for key, row in agents.items()
        if is_starting(row, "hand_over")
    ]
    results += [
        _settle_cut_off(store, state, key, carried.agent["launch_id"])
        for key, carried in state.carried.items()
        if is_starting(carried.agent, "hand_over")
        and not is_starting(agents.get(key) or {}, "hand_over")
    ]
    return results


@contextmanager
def _only_here(store: RebootStore) -> Iterator[bool]:
    """Keep other processes from handing over and settling. Never wait for them.

    Yields whether that worked. Take this before the lock of the store, never
    inside it.
    """
    # The recovery job watches *.json there, and must not wake up for this.
    path = store.path.with_suffix(".hand-over.lock")
    with ExitStack() as held:
        try:
            held.enter_context(file_lock(path, timeout=0))
            ours = True
        except GateError as error:
            if error.code != "lock_timeout":
                raise
            ours = False
        yield ours


def leave_command(turn: Turn) -> None:
    """Free what a command still holds for an agent that will not start."""
    from sase.monitor.hand_over import leave_to_person

    leave_to_person(_project_of(turn), turn.turn_dir)


def _start_agent(turn: Turn) -> Fate:
    from sase.monitor.hand_over import hand_over

    try:
        hand_over(_project_of(turn), turn.turn_dir)
    except Exception as error:  # noqa: BLE001 - the receipts say how far it got.
        _log.warning("Cannot hand %s over", turn.turn_dir, exc_info=True)
        fate = _fate_of(turn)
        if fate.kind in ("back", "open"):
            return fate
        if fate.kind == "unclear" and fate.note:
            return fate
        return Fate(fate.kind, str(error) or type(error).__name__)
    return Fate("back")


def _fate_of(turn: Turn) -> Fate:
    from sase.monitor.hand_over import hand_over_evidence

    evidence = hand_over_evidence(_project_of(turn), turn.turn_dir)
    match evidence.verdict:
        case "launched":
            return Fate("back")
        case "starting":
            return Fate("open")
        case "none":
            return Fate("never", "it was interrupted before its agent started")
        case _:
            return Fate("unclear", evidence.reason or "")


def _settle_cut_off(
    store: RebootStore, state: RebootState, key: str, launch_id: str
) -> ReturnResult:
    """Decide again about a command that was being handed over when the machine
    went down. If its agent did start, the command itself is over."""
    fate = _fate_of(state.turns[key])
    doubts: dict[str, Literal["liveness", "start_saved"]] = {}
    if fate.kind in ("open", "unclear"):
        doubts[key] = "liveness"
    (judged,) = judge_turns(state, [state.turns[key]], doubts=doubts)
    return decide_again(store, state, launch_id, judged, note=fate.note)


def _project_of(turn: Turn) -> str:
    return Path(turn.project_file).parent.name


__all__ = ["hand_over_command", "leave_command", "settle_hand_overs"]
