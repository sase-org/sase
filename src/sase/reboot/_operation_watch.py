"""What a planned restart saw of the live agents, for how long, and what a person
accepted about them. The core chooses the next step from that.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Iterable
from dataclasses import asdict, dataclass, replace
from typing import Any

from sase.agent.hijack import ledger
from sase.core.machine_restart_facade import next_restart_action
from sase.reboot._pause_stop import hold_observation
from sase.reboot.facts import JudgedTurn, liveness_in_this_boot, pause_hijack_id
from sase.reboot.records import UnreadableRecord
from sase.reboot.state import RebootState, Turn

_log = logging.getLogger(__name__)

type _Json = dict[str, Any]

#: How long a finished runner gets to exit before the reboot goes ahead.
_EXIT_WAIT_SECONDS = 30.0
#: How long an agent that just left the queue gets to claim its workspace.
_START_WAIT_SECONDS = 10.0
#: Verdicts whose process is expected to finish or be paused before rebooting.
_WATCHED_VERDICTS = frozenset({"finish_first", "pause"})


@dataclass(frozen=True, slots=True)
class _Leaving:
    judged: JudgedTurn
    since: float


class Watch:
    """The memory of one restart between two looks at the machine.

    Times are monotonic, and belong to one exact turn: another member of the same
    session, or another process, starts afresh and needs its own answer.
    """

    def __init__(
        self,
        agreed: Iterable[JudgedTurn],
        *,
        worker_wait: float,
        monotonic: Callable[[], float],
    ) -> None:
        """*agreed* are the turns of the preview that the person agreed to."""
        self._now = monotonic
        self._began = monotonic()
        self._worker_wait = worker_wait
        self._finishing: dict[Turn, float] = {}
        agreed_list = list(agreed)
        self._shown = {t.turn: t.verdict["verdict"] for t in agreed_list}
        self._accepted = [
            self._candidate(t)
            for t in agreed_list
            if t.verdict["verdict"] == "needs_user"
        ]
        self._processes: dict[tuple[int, str], JudgedTurn] = {}
        self._leaving: dict[tuple[int, str], _Leaving] = {}
        self._homeless: dict[Turn, float] = {}
        """When each turn was first seen without a workspace."""
        for judged in agreed_list:
            self._remember_process(judged)
        self.turns: dict[str, JudgedTurn] = {}
        """The newest look, by turn directory."""

    def see(self, turns: Iterable[JudgedTurn]) -> list[JudgedTurn]:
        """Take in a fresh look. Return what the person has not been told yet."""
        self.turns = {judged.turn.turn_dir: judged for judged in turns}
        now = self._now()
        seen_processes: set[tuple[int, str]] = set()
        news = []
        for judged in self.turns.values():
            turn, verdict = judged.turn, judged.verdict["verdict"]
            if verdict == "finish_first":
                self._finishing.setdefault(turn, now)
            else:
                self._finishing.pop(turn, None)
            if _is_homeless(judged):
                self._homeless.setdefault(turn, now)
            if self._shown.get(turn) != verdict:
                self._shown[turn] = verdict
                news.append(judged)
            if (process := _process_key(turn)) is not None:
                seen_processes.add(process)
                self._leaving.pop(process, None)
                self._remember_process(judged)
        self._prune_leaving(now)
        for process in list(self._processes):
            if process in seen_processes:
                continue
            judged = self._processes.pop(process)
            if liveness_in_this_boot(*process) == "alive":
                self._leaving[process] = _Leaving(_leaving_turn(judged), now)
        return news

    def leaving(self) -> tuple[list[JudgedTurn], float]:
        """Return finished turns whose processes are still exiting, and how long left."""
        now = self._now()
        self._prune_leaving(now)
        if not self._leaving:
            return [], 0.0
        remaining = max(
            max(0.0, _EXIT_WAIT_SECONDS - (now - entry.since))
            for entry in self._leaving.values()
        )
        return [entry.judged for entry in self._leaving.values()], remaining

    def starting(self) -> tuple[list[JudgedTurn], float]:
        """Return turns that may only not have their workspace yet, and how long left.

        Whoever the person already left behind is not waited for.
        """
        now = self._now()
        accepted = [candidate["turn"] for candidate in self._accepted]
        left = {
            key: _START_WAIT_SECONDS - (now - self._homeless[judged.turn])
            for key, judged in self.turns.items()
            if _is_homeless(judged) and asdict(judged.turn) not in accepted
        }
        starting = [key for key, seconds in left.items() if seconds > 0]
        return (
            [_starting_turn(self.turns[key]) for key in starting],
            max((left[key] for key in starting), default=0.0),
        )

    def next_step(
        self, state: RebootState, *, interactive: bool, churned: bool
    ) -> _Json:
        """Ask the core what to do now, with fresh evidence of every pause."""
        assert state.record is not None
        return next_restart_action(
            state.record,
            [self._candidate(judged) for judged in self.turns.values()],
            confirmed=self._accepted,
            observations=_observe_pauses(state),
            worker_wait_seconds=self._worker_wait,
            worker_elapsed_seconds=max(0.0, self._now() - self._began),
            canceled=False,
            interactive=interactive,
            # Every step follows a look of its own.
            rescanned=state.record["state"] == "pausing",
            churn_limit_reached=churned,
        )

    def accept(self, keys: Collection[str]) -> None:
        """Leave these exact turns to the person, as the newest look shows them."""
        self._accepted += [self._candidate(self.turns[key]) for key in keys]

    def extend(self, keys: Collection[str]) -> None:
        """Give these finishing turns another interval."""
        for key in keys:
            self._finishing[self.turns[key].turn] = self._now()

    def _candidate(self, judged: JudgedTurn) -> _Json:
        now = self._now()
        return {
            "turn": asdict(judged.turn),
            "verdict": judged.verdict,
            "finishing_seconds": max(0.0, now - self._finishing.get(judged.turn, now)),
        }

    def _remember_process(self, judged: JudgedTurn) -> None:
        key = _process_key(judged.turn)
        if key is None:
            return
        if judged.verdict["verdict"] in _WATCHED_VERDICTS:
            self._processes[key] = judged
        else:
            self._processes.pop(key, None)

    def _prune_leaving(self, now: float) -> None:
        for process in list(self._leaving):
            entry = self._leaving[process]
            if (
                now - entry.since >= _EXIT_WAIT_SECONDS
                or liveness_in_this_boot(*process) != "alive"
            ):
                del self._leaving[process]


def _process_key(turn: Turn) -> tuple[int, str] | None:
    if turn.pid is None or turn.boot_id is None:
        return None
    return turn.pid, turn.process_identity


def _is_homeless(judged: JudgedTurn) -> bool:
    verdict = judged.verdict
    return verdict["verdict"] == "needs_user" and verdict["reason"] == "no_workspace"


def _starting_turn(judged: JudgedTurn) -> JudgedTurn:
    return replace(judged, verdict={**judged.verdict, "text": "is starting"})


def _leaving_turn(judged: JudgedTurn) -> JudgedTurn:
    return JudgedTurn(
        judged.turn,
        judged.name,
        {
            "key": judged.turn.turn_dir,
            "verdict": "finish_first",
            "reason": "finishing",
            "text": "is exiting",
        },
    )


def _observe_pauses(state: RebootState) -> list[_Json]:
    """Look at the hold of every agent that the restart began to stop.

    A hold that cannot be verified is left out, and the core then calls off the
    restart.
    """
    assert state.record is not None
    observations = []
    for key, row in state.record["agents"].items():
        if row["state"] == "listed":
            continue
        hijack = ledger.load_record(pause_hijack_id(state.record["restart_id"], key))
        if hijack is None:
            continue
        try:
            observations.append(hold_observation(state, state.turns[key], hijack))
        except (OSError, RuntimeError, ValueError, UnreadableRecord):
            _log.warning("Cannot verify the pause of %s", key, exc_info=True)
    return observations


__all__ = ["Watch"]
