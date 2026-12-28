"""Call off a planned restart and continue what it paused, in the same boot.

:func:`roll_back` is the one way to do that, for the command that runs the
restart as well as for the recovery job once that command is gone. It can end
anywhere, and the next pass goes on from what is saved. It stops no agent that
the restart had not begun to stop, starts no waiting agent or watched command
again, and never orders a reboot.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sase.agent.hijack.recover import RecoveryDeps
from sase.reboot.errors import RebootStateMoved, RebootStoreError
from sase.reboot.launch_hold import release_launch_hold
from sase.reboot.owner import RebootOwned, RebootOwner, own_reboot
from sase.reboot.pause import pause_turn
from sase.reboot.readiness import Readiness
from sase.reboot.returns import ReturnResult
from sase.reboot.state import RebootState
from sase.reboot.status import diagnostic
from sase.reboot.store import RebootStore
from sase.reboot.successor import continue_turn, settle_continuations

_log = logging.getLogger(__name__)

#: How long a machine may take to go down after the order. If it is still up
#: then, the reboot failed.
SHUTDOWN_SECONDS = 60.0
#: How long one agent may keep a pass. A later pass settles its launch.
_RETURN_SECONDS = 15.0
_GOING_AHEAD = frozenset({"preparing", "pausing", "rebooting"})


@dataclass(slots=True)
class Rollback:
    """What one pass did, and what is left."""

    finished: bool = False
    """The restart is called off, and every agent is accounted for."""
    results: list[ReturnResult] = field(default_factory=list)
    """What became of the agents that this pass looked at."""
    waiting: dict[str, str] = field(default_factory=dict)
    """What is in the way of the others, by turn. A later pass tries again."""
    warnings: list[str] = field(default_factory=list)


def roll_back(
    owner: RebootOwner,
    restart_id: str,
    *,
    reason: str,
    seconds: float,
    readiness: Readiness | None = None,
    deps: RecoveryDeps | None = None,
) -> Rollback:
    """Call off *restart_id* and spend about *seconds* on continuing its agents.

    Stop pausing agents first, and wait for the pauses that are under way.
    *reason* is shown to the user. Calling this again goes on with what is left,
    and does nothing once that is all done. Raises
    :class:`~sase.reboot.errors.RebootStateMoved` if the machine restarted after
    all, or if the newest restart is another one.
    """
    owner.check()
    store = owner.store
    deadline = time.monotonic() + seconds
    done = Rollback()
    # The store also makes sure that the boot is still the same.
    with store.change(restart_id) as change:
        state = _planned(change.state)
        if state in _GOING_AHEAD:
            change.advance([{"event": "cancel_began", "note": diagnostic(reason)}])
        elif state not in {"canceling", "canceled"}:
            raise RebootStateMoved(f"the restart is {state} already")
    saved = change.state
    assert saved.record is not None
    try:
        release_launch_hold(saved.record)
    except Exception as error:  # noqa: BLE001 - the hold is not worth an agent.
        # It would only queue the agents that are continued now.
        _log.warning("Cannot release the hold of %s", restart_id, exc_info=True)
        done.warnings.append(f"cannot let other agents start again: {error}")
        return done
    if state == "canceled":
        done.finished = True
        return done

    _finish_pauses(store, saved, done, deadline)
    done.results += settle_continuations(store, _read(store, restart_id))
    _continue_agents(store, restart_id, done, deadline, readiness or Readiness(), deps)
    _save_notes(store, restart_id, done.waiting)
    with store.change(restart_id) as change:
        try:
            change.advance([{"event": "canceled"}])
            done.finished = True
        except ValueError:
            # Agents are still on their way, or have to wait.
            done.finished = False
    return done


def roll_back_abandoned(store: RebootStore, *, seconds: float) -> Rollback | None:
    """Call off a planned restart whose operation is gone. For the recovery job.

    Returns ``None`` if no planned restart is under way in this boot, so that the
    job has its ordinary work to do. Note the running boot first.
    """
    if _under_way(store.read()) is None:
        return None
    try:
        with own_reboot(store) as owner:
            # Its owner may have finished it just now, or gone further.
            record = _under_way(store.read())
            if record is None:
                return None
            state = record["state"]
            if state == "rebooting" and _may_be_going_down(record):
                return Rollback()
            return roll_back(
                owner,
                record["restart_id"],
                reason="The machine did not restart."
                if state == "rebooting"
                else "The reboot command ended early.",
                seconds=seconds,
            )
    except RebootOwned:
        # However long that takes, whoever runs the restart also calls it off.
        return Rollback()


def _under_way(state: RebootState | None) -> Mapping[str, Any] | None:
    """Return the record of a planned restart that did not happen yet."""
    record = state.record if state else None
    if (
        state is None
        or record is None
        or _planned(state) not in {*_GOING_AHEAD, "canceling"}
        or record["ended_boot_id"] != state.boot.boot_id
    ):
        return None
    return record


def _planned(state: RebootState) -> str | None:
    """Return where the newest restart stands, if it is a planned one."""
    record = state.record
    return record["state"] if record and record["kind"] == "planned" else None


def _may_be_going_down(record: Mapping[str, Any]) -> bool:
    """Return whether the order is too recent to say that the reboot failed.

    The order is the last change of the record. If the clock was set back since
    then, the distance still ends the wait.
    """
    return abs(time.time() - float(record["updated_at"])) < SHUTDOWN_SECONDS


def _read(store: RebootStore, restart_id: str) -> RebootState:
    state = store.read()
    if state is None or not state.record or state.record["restart_id"] != restart_id:
        raise RebootStateMoved("another restart took over")
    return state


def _finish_pauses(
    store: RebootStore, state: RebootState, done: Rollback, deadline: float
) -> None:
    """Find out how far each pause got that nobody confirmed.

    A turn that was not told to stop yet keeps running. A stop that had begun is
    completed, because its runner may have seen the request already.
    """
    assert state.record is not None
    for key, row in _longest_waiting(state):
        if row["state"] != "pausing":
            continue
        if time.monotonic() >= deadline:
            done.waiting[key] = "its pause has not been checked yet"
            continue
        paused = pause_turn(store, state.record["restart_id"], state.turns[key])
        if _read(store, state.record["restart_id"]).agent_row(key)["state"] == (
            "pausing"
        ):
            done.waiting[key] = paused.reason


def _continue_agents(
    store: RebootStore,
    restart_id: str,
    done: Rollback,
    deadline: float,
    readiness: Readiness,
    deps: RecoveryDeps | None,
) -> None:
    """Continue the agents that agreed to it. The others stay on hold."""
    state = _read(store, restart_id)
    for key, row in _longest_waiting(state):
        if row["state"] == "starting":
            done.waiting[key] = "its new turn has not confirmed that it started"
            continue
        if row["state"] not in {"paused", "pending"} or not row.get("hold"):
            continue
        left = deadline - time.monotonic()
        if left <= 0:
            done.waiting.setdefault(key, "it has not been its turn yet")
            continue
        try:
            result = continue_turn(
                store,
                key,
                readiness=readiness,
                seconds=min(left, _RETURN_SECONDS),
                deps=deps,
            )
        except RebootStoreError:
            raise
        except Exception as error:  # noqa: BLE001 - the others can still go on.
            _log.warning("Cannot continue %s", key, exc_info=True)
            done.warnings.append(f"cannot continue {key}: {error}")
            done.waiting[key] = str(error) or type(error).__name__
            continue
        done.results.append(result)
        now = _read(store, restart_id).agent_row(key)["state"]
        if now in {"paused", "pending", "starting"}:
            done.waiting[key] = result.note or "it is not ready to go on yet"


def _longest_waiting(state: RebootState) -> list[tuple[str, dict[str, Any]]]:
    agents: dict[str, dict[str, Any]] = state.record["agents"] if state.record else {}
    return sorted(agents.items(), key=lambda pair: (pair[1]["updated_at"], pair[0]))


def _save_notes(
    store: RebootStore, restart_id: str, waiting: Mapping[str, str]
) -> None:
    """Say in the record why agents did not go on, where that is news."""

    def news(state: RebootState) -> list[dict[str, Any]]:
        agents = state.record["agents"] if state.record else {}
        return [
            {"event": "agent_deferred", "key": key, "note": note}
            for key, note in waiting.items()
            if agents[key]["state"] in {"pausing", "paused", "pending"}
            and agents[key]["note"] != note
        ]

    if news(_read(store, restart_id)):
        with store.change(restart_id) as change:
            change.advance(news(change.state))


__all__ = ["SHUTDOWN_SECONDS", "Rollback", "roll_back", "roll_back_abandoned"]
