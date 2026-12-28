"""Bring back what a restart cut off, one bounded pass after another.

:func:`look_after_boot` is the short first look when the service host starts. It
finds out who was cut off and keeps their claims, and starts nobody.
:func:`recover` is what the ``reboot_recovery`` job does on each tick, until the
restart is dealt with and the user got one summary. A pass can end anywhere, and
the next one goes on from what is saved. If a planned restart did not happen, the
job calls it off as soon as nobody runs it any more.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sase.reboot.errors import RebootStoreError
from sase.reboot.handover import (
    hand_over_command,
    leave_command,
    settle_hand_overs,
)
from sase.reboot.launch_hold import release_launch_hold
from sase.reboot.notice import is_worth_a_notice, post_restart_notice
from sase.reboot.readiness import Readiness
from sase.reboot.replay import bring_back, leave_if_over, settle_launches
from sase.reboot.returns import ReturnResult, is_due
from sase.reboot.rollback import Rollback, roll_back_abandoned
from sase.reboot.scan import ScanResult, scan_for_cut_off_agents
from sase.reboot.state import RebootState, Turn
from sase.reboot.store import RebootStore

_log = logging.getLogger(__name__)

#: How much of a pass the search may take, so that agents that are already
#: decided about do not have to wait for the rest.
_SCAN_SHARE = 0.5
#: How long one agent may keep a pass. If it takes longer, a later pass settles
#: its launch.
_RETURN_SECONDS = 15.0
_STARTUP_LOCK_SECONDS = 2.0
#: What the restart record says about agents that do not come back by themselves.
_LEFT_STATES = frozenset({"held", "needs_you", "left_alone"})


# --- When the service host starts -------------------------------------------


def look_after_boot(store: RebootStore, *, seconds: float) -> str | None:
    """Look for cut-off agents for at most *seconds*, whatever happens.

    Returns what is still left for the job to do, in words, or ``None``. This
    never raises, starts no agent and does not use the network. A disk that does
    not answer keeps the work waiting, but not the caller.
    """
    problems = ["it is not done yet"]

    def look() -> None:
        try:
            problems[:] = _look(store, seconds)
        except Exception as error:  # noqa: BLE001 - the host has to start.
            problems[:] = [str(error) or type(error).__name__]

    worker = threading.Thread(target=look, name="reboot-recovery", daemon=True)
    worker.start()
    worker.join(seconds)
    return "; ".join(problems) or None


def _look(store: RebootStore, seconds: float) -> list[str]:
    deadline = time.monotonic() + seconds
    store.observe_boot(timeout=_STARTUP_LOCK_SECONDS)
    # The search cannot end while a launch from before the restart is open.
    settle_launches(store)
    settle_hand_overs(store)
    scan = scan_for_cut_off_agents(
        store,
        # Leave time to save what was found.
        seconds=(deadline - time.monotonic()) * 0.8,
        lock_seconds=_STARTUP_LOCK_SECONDS,
    )
    return list(scan.unfinished)


# --- On every tick ----------------------------------------------------------


@dataclass(slots=True)
class RecoveryPass:
    """What one pass did, and what is left."""

    decided: int = 0
    """Agents that this pass decided about."""
    back: int = 0
    not_started: int = 0
    """Launches that failed and may be repeated."""
    left: int = 0
    """Agents that turned out not to start any more."""
    notices: int = 0
    settled: bool = False
    """This pass finished the restart."""
    planned: bool = False
    """A planned restart is under way in this boot, so there is nothing to recover."""
    canceled: bool = False
    """This pass finished calling off a planned restart that did not happen."""
    waiting: dict[str, str] = field(default_factory=dict)
    """What is in the way of agents that could not start yet, by agent."""
    warnings: list[str] = field(default_factory=list)

    def count(self, result: ReturnResult) -> None:
        if result.outcome == "back":
            self.back += 1
        elif result.outcome == "not_started":
            self.not_started += 1
        elif result.outcome == "left":
            self.left += 1


def recover(store: RebootStore, *, seconds: float) -> RecoveryPass:
    """Work on the newest restart for about *seconds*.

    Raises :class:`~sase.reboot.errors.RebootStoreError` if the saved state is of
    no use, or if another process was faster. What was done by then stands.
    """
    deadline = time.monotonic() + seconds
    done = RecoveryPass()
    store.observe_boot()
    if (rollback := roll_back_abandoned(store, seconds=seconds)) is not None:
        _note_rollback(done, rollback)
        _deliver_notices(store, done)
        return done
    _release_launch_hold(store, done)
    for result in (*settle_launches(store), *settle_hand_overs(store)):
        done.count(result)
    scan = scan_for_cut_off_agents(store, seconds=seconds * _SCAN_SHARE)
    _note_scan(done, scan)
    _start_due_agents(store, done, deadline)
    _free_left_commands(store, done)
    if scan.complete:
        done.settled = _settle(store)
    _deliver_notices(store, done)
    return done


def _note_rollback(done: RecoveryPass, rollback: Rollback) -> None:
    done.planned = True
    done.canceled = rollback.finished
    done.waiting |= rollback.waiting
    done.warnings += rollback.warnings
    for result in rollback.results:
        done.count(result)


def _release_launch_hold(store: RebootStore, done: RecoveryPass) -> None:
    """Let agents start again after a planned restart.

    The hold ends with the process that armed it, but the new boot may have given
    its PID to another one.
    """
    state = store.read()
    if state is None or state.record is None or state.record["kind"] != "planned":
        return
    if state.record["state"] not in {"recovering", "settled", "canceled"}:
        # It began just now, and needs its hold.
        return
    try:
        release_launch_hold(state.record)
    except Exception as error:  # noqa: BLE001 - it expires by itself.
        _log.warning("Cannot release the hold of the restart", exc_info=True)
        done.warnings.append(f"cannot let other agents start again: {error}")


def _note_scan(done: RecoveryPass, scan: ScanResult) -> None:
    done.decided = scan.decided
    done.warnings += scan.unfinished


def _start_due_agents(store: RebootStore, done: RecoveryPass, deadline: float) -> None:
    """Start the agents that are due, those that waited longest first.

    A failed launch puts its agent behind the others, and one that cannot start
    yet is passed over, so nobody is kept waiting by somebody else.
    """
    state = store.read()
    if state is None:
        return
    readiness = Readiness()
    for key in due_agents(state):
        left = deadline - time.monotonic()
        if left <= 0:
            break
        turn = state.turns[key]
        try:
            if state.agent_row(key)["how"] == "continue":
                from sase.config import get_reboot_continue_after_unplanned
                from sase.reboot.successor import continue_turn

                result = continue_turn(
                    store,
                    key,
                    readiness=readiness,
                    seconds=min(left, _RETURN_SECONDS),
                    continue_after_unplanned=get_reboot_continue_after_unplanned(),
                )
                done.count(result)
                if result.outcome == "deferred":
                    done.waiting[key] = result.note
                continue
            # Whoever was stopped does not have to wait for a network or a login.
            if (over := leave_if_over(store, key)) is not None:
                done.count(over)
                continue
            if (blocker := _blocker(turn, readiness)) is not None:
                done.waiting[key] = blocker
                continue
            if state.agent_row(key)["how"] == "hand_over":
                done.count(hand_over_command(store, key))
            else:
                done.count(bring_back(store, key, seconds=min(left, _RETURN_SECONDS)))
        except RebootStoreError:
            raise
        except Exception as error:  # noqa: BLE001 - the others can still start.
            _log.warning("Cannot bring %s back", key, exc_info=True)
            done.warnings.append(f"cannot bring {key} back: {error}")
    _save_blockers(store, done.waiting)


def _free_left_commands(store: RebootStore, done: RecoveryPass) -> None:
    """Free the workspaces that are kept for agents which will not start.

    Somebody may settle a cut-off command before it is decided about. Its
    workspace then stays reserved for the follow-up agent.
    """
    state = store.read()
    if state is None or state.record is None or not state.has_active_restart:
        return
    for key, row in state.record["agents"].items():
        if row["state"] not in _LEFT_STATES:
            continue
        try:
            leave_command(state.turns[key])
        except Exception as error:  # noqa: BLE001 - the next pass tries again.
            _log.warning("Cannot free what %s holds", key, exc_info=True)
            done.warnings.append(f"cannot free what {key} holds: {error}")


def due_agents(state: RebootState) -> list[str]:
    """Return the agents that can be started now, the longest untouched first."""
    agents: Mapping[str, Any] = {} if state.record is None else state.record["agents"]
    due = [(row["updated_at"], key) for key, row in agents.items() if is_due(row)]
    return [key for _, key in sorted(due)]


def _blocker(turn: Turn, readiness: Readiness) -> str | None:
    """Return what the agent of *turn* needs and does not have, in words.

    The beads come last. What others canceled while this machine was down only
    shows once they are up to date, and that needs the network.
    """
    from sase.agent.runner_start_read import read_runner_start
    from sase.bead.workspace import resolve_primary_workspace_for_project
    from sase.reboot.records import read_turn_records

    project = Path(turn.project_file).parent.name
    records = read_turn_records(turn.turn_dir)
    if records.is_command:
        # Its follow-up agent works where the command ran.
        checkout, needs_git = records.text("workspace_dir"), project != "home"
    else:
        start = read_runner_start(turn.artifacts_dir).start
        if start is None:
            # Whoever brings it back finds that out and says so.
            return None
        checkout, needs_git = start.workspace_dir, not start.is_home_mode
    if needs_git:
        primary = resolve_primary_workspace_for_project(project)
        if (blocker := readiness.of_git(checkout, primary)) is not None:
            return blocker
    provider = records.text("llm_provider")
    if provider and (blocker := readiness.of_provider(provider)) is not None:
        return blocker
    return readiness.of_beads(project) if turn.bead_id else None


def _save_blockers(store: RebootStore, blockers: Mapping[str, str]) -> None:
    """Say in the record why agents did not start, where that is news."""
    state = store.read()
    if state is None or state.record is None or not blockers:
        return

    def news(state: RebootState) -> list[dict[str, str]]:
        due = due_agents(state)
        agents = state.record["agents"] if state.record else {}
        return [
            {"event": "agent_deferred", "key": key, "note": note}
            for key, note in blockers.items()
            if key in due and agents[key].get("note") != note
        ]

    if news(state):
        with store.change(state.record["restart_id"]) as change:
            change.advance(news(change.state))


def _settle(store: RebootStore) -> bool:
    """Finish the restart if it owes nobody anything any more."""
    state = store.read()
    if state is None or state.record is None or not state.has_active_restart:
        return False
    with store.change(state.record["restart_id"]) as change:
        try:
            change.advance([{"event": "settled"}])
        except ValueError:
            # Agents are still on their way, or have to wait.
            return False
        if is_worth_a_notice(change.state.record or {"agents": {}}):
            change.queue_notice()
    return True


def _deliver_notices(store: RebootStore, done: RecoveryPass) -> None:
    """Post each summary that the user did not get yet."""
    state = store.read()
    if state is None or state.record is None:
        return
    for restart_id in state.pending_notices:
        record = state.record_of(restart_id)
        if record is None:
            continue
        problem = None
        try:
            done.notices += post_restart_notice(record, state.turns)
        except Exception as error:  # noqa: BLE001 - the next pass tries again.
            _log.warning("Cannot post the summary of %s", restart_id, exc_info=True)
            problem = str(error) or type(error).__name__
            done.warnings.append(f"cannot post the summary: {problem}")
        with store.change(state.record["restart_id"]) as change:
            change.notice_tried(restart_id, error=problem)


__all__ = ["RecoveryPass", "due_agents", "look_after_boot", "recover"]
