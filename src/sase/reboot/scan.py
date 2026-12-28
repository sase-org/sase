"""Find every agent that a restart cut off, and decide what becomes of it.

The scan can stop at any moment, and a later process goes on where it stopped.
Each decision is saved as soon as it is made. The boots that ended count as
handled only once everything was looked at and decided. Until then, an agent that
is missing from the restart record is unknown, not safe to clean up.

Nothing is started here. A decision to start an agent only says that it may be.
"""

from __future__ import annotations

import time
from collections.abc import Container, Iterable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from itertools import batched
from typing import Any

from sase.reboot.change import RebootChange
from sase.reboot.errors import RebootStateMoved
from sase.reboot.facts import JudgedTurn, judge_turns, turn_of_process
from sase.reboot.pause import pause_turn
from sase.reboot.search import SearchPosition, group_by_process, search_for_turns
from sase.reboot.state import RebootState, Turn
from sase.reboot.store import RebootStore

#: How many turns to decide about between two looks at the time.
_TURNS_AT_ONCE = 20


@dataclass(frozen=True, slots=True)
class ScanResult:
    """What one pass of the scan came to."""

    complete: bool
    """Every agent that a restart cut off is accounted for. A complete scan can
    still have found nobody."""
    decided: int = 0
    """How many agents this pass decided about."""
    unfinished: tuple[str, ...] = ()
    """What is still in the way, in words, if the scan is not complete."""


def scan_for_cut_off_agents(
    store: RebootStore, *, seconds: float, lock_seconds: float = 5.0
) -> ScanResult:
    """Look for cut-off agents for about *seconds*, and save what was decided.

    Notes the running boot first, so every caller sees that a recovery is due.
    While bringing agents back is switched off, nobody is looked for. The boots
    then count as handled, so switching it on later brings nobody back from them.
    Raises :class:`~sase.reboot.errors.RebootStoreError` if the saved state is of
    no use, busy, or changed by somebody else. What was saved before that stands.
    """
    deadline = time.monotonic() + seconds
    state = store.observe_boot(timeout=lock_seconds)
    if not state.unhandled_boot_ids:
        return ScanResult(complete=True)
    return _Scan(store, state, deadline, lock_seconds).run()


class _Scan:
    def __init__(
        self,
        store: RebootStore,
        state: RebootState,
        deadline: float,
        lock_seconds: float,
    ) -> None:
        self._store = store
        self._state = state
        self._deadline = deadline
        self._lock_seconds = lock_seconds
        self._decided = 0

    def run(self) -> ScanResult:
        from sase.config import get_reboot_recover_agents

        # Even with discovery disabled, finish transfers already in progress.
        self._carry_pauses()
        position = (
            self._search()
            if get_reboot_recover_agents()
            else SearchPosition(stage="done")
        )
        if not position.is_done:
            return self._stopped("the search for cut-off agents is not done")
        processes = group_by_process(position.found)
        carried_on = {turn.directory for ran in processes for turn in ran[:-1]}
        turns = [*self._owed_turns(), *map(turn_of_process, processes)]
        if not self._decide(turns, carried_on):
            return self._stopped("some agents still have to be decided about")
        if unfinished := self._finish_pauses():
            return ScanResult(False, self._decided, tuple(unfinished))
        return self._finish(position)

    def _carry_pauses(self) -> None:
        """Adopt the original transfer or consent, never a newly discovered pin."""
        if not self._state.carried:
            return
        with self._change() as change:
            agents = self._record(change.state)["agents"]
            events = [
                {"event": "agent_carried", "key": key, "agent": entry.agent}
                for key, entry in change.state.carried.items()
                if key not in agents
                and (entry.agent.get("hold") or entry.agent.get("pause_restart_id"))
            ]
            if events:
                change.advance(events)
        self._state = change.state

    def _search(self) -> SearchPosition:
        before = SearchPosition.decode(self._state.scan_position)
        if before.is_done:
            return before
        position = search_for_turns(self._state, before, out_of_time=self._out_of_time)
        with self._change() as change:
            if change.state.scan_position != self._state.scan_position:
                raise RebootStateMoved("another process went on with the search")
            change.save_scan_position(position.encode())
        self._state = change.state
        return position

    def _owed_turns(self) -> list[Turn]:
        """Return the agents that the restart knew before anybody searched."""
        keys = [*self._state.carried, *self._record(self._state)["agents"]]
        return [self._state.turns[key] for key in dict.fromkeys(keys)]

    def _decide(self, turns: Iterable[Turn], carried_on: Container[str]) -> bool:
        """Decide about *turns*. Return whether there was time for all of them."""
        # What was found goes before what the restart knew about the same turn.
        newest = {turn.turn_dir: turn for turn in turns}
        due = [
            turn
            for turn in newest.values()
            if _is_undecided(self._state, turn.turn_dir)
            and not _is_launch_unsettled(self._state, turn)
        ]
        for number, batch in enumerate(batched(due, _TURNS_AT_ONCE)):
            if number and self._out_of_time():
                return False
            self._save_decisions(judge_turns(self._state, batch, carried_on))
        return True

    def _save_decisions(self, judged: Sequence[JudgedTurn]) -> None:
        with self._change() as change:
            # Another process may have decided meanwhile, and even started one.
            due = [
                row for row in judged if _is_undecided(change.state, row.turn.turn_dir)
            ]
            if due:
                # A preliminary 'continue' is never a launch decision. Save the
                # exact pre-pin claim alongside the other agents' decisions.
                change.advance(
                    [
                        {"event": "agent_pausing", "key": row.turn.turn_dir}
                        if row.verdict.get("needs_pause")
                        else row.decision
                        for row in due
                    ],
                    turns=[row.turn for row in due],
                )
        self._state = change.state
        self._decided += sum(not row.verdict.get("needs_pause") for row in due)

    def _finish_pauses(self) -> list[str]:
        """Spend the remaining budget on custody after checkpointing waiters."""
        record = self._record(self._state)
        problems: list[str] = []
        pauses = [
            key
            for key, row in record["agents"].items()
            if row["state"] in {"pausing", "paused"}
        ]
        # Resume after the last failed transfer so a slow checkout cannot
        # consume every pass before another gets a chance.
        after = self._state.scan_position.get("pause_after")
        if isinstance(after, str) and after in pauses:
            split = pauses.index(after) + 1
            pauses = pauses[split:] + pauses[:split]
        for key in pauses:
            if self._out_of_time():
                problems.append("some workspaces still need to be paused")
                break
            row = record["agents"][key]
            turn = self._state.turns[key]
            problem = "cannot verify the pause"
            transferred = row["state"] == "paused"
            if row["state"] == "pausing":
                result = pause_turn(self._store, record["restart_id"], turn)
                transferred = result.custody
                if not transferred:
                    problem = result.reason
            (judged,) = judge_turns(self._state, [turn])
            # Keep a partial transfer repairable, even if its marker is already
            # on disk. A real result, stop or cancellation still takes priority.
            stopped = judged.verdict["verdict"] in {"stay_stopped", "unchanged"}
            with self._change() as change:
                current = self._record(change.state)["agents"][key]
                if current == row and change.state.turns[key] == turn:
                    if stopped or (transferred and judged.verdict.get("hold")):
                        change.advance([judged.decision])
                        self._decided += 1
                    else:
                        problems.append(f"cannot pause {judged.name or key}: {problem}")
                        change.save_scan_position(
                            {**change.state.scan_position, "pause_after": key}
                        )
            self._state = change.state
        return problems

    def _finish(self, position: SearchPosition) -> ScanResult:
        """Retire the boots if nothing is left, and otherwise say what is."""
        with self._change() as change:
            unfinished = [f"cannot look at {gap}" for gap in position.gaps]
            unfinished += [
                f"{_name_of(change.state, key)} was being started again when the "
                "machine went down"
                for key in change.state.carried
            ]
            if position.gaps:
                # Look everywhere again. What was decided stays decided.
                change.save_scan_position({})
            elif not unfinished:
                change.save_scan_position({})
                change.retire_boots()
        self._state = change.state
        return ScanResult(not unfinished, self._decided, tuple(unfinished))

    def _stopped(self, reason: str) -> ScanResult:
        return ScanResult(False, self._decided, (reason,))

    def _change(self) -> AbstractContextManager[RebootChange]:
        return self._store.change(
            self._record(self._state)["restart_id"], timeout=self._lock_seconds
        )

    @staticmethod
    def _record(state: RebootState) -> dict[str, Any]:
        if state.record is None:
            raise RebootStateMoved("a boot has ended without a restart record")
        return state.record

    def _out_of_time(self) -> bool:
        return time.monotonic() >= self._deadline


def _is_undecided(state: RebootState, key: str) -> bool:
    """Return whether the newest restart has said nothing about an agent yet.

    A decision is only made once. After it, the agent may already be on its way.
    """
    agents = (state.record or {"agents": {}})["agents"]
    return key not in agents or agents[key]["state"] == "listed"


def _is_launch_unsettled(state: RebootState, turn: Turn) -> bool:
    """Return whether an interrupted recovery may have started the agent.

    If the turn names a newer process than the restart knew, the launch did
    happen, and the files say how far it got. Otherwise only whoever launches
    agents can find out.
    """
    carried = state.carried.get(turn.turn_dir)
    return (
        carried is not None
        and carried.agent["state"] == "starting"
        and state.turns[turn.turn_dir].process_identity == turn.process_identity
    )


def _name_of(state: RebootState, key: str) -> str:
    return state.carried[key].agent.get("name") or key


__all__ = ["ScanResult", "scan_for_cut_off_agents"]
