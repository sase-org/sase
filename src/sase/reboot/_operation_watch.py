"""What a planned restart saw of the live agents, for how long, and what a person
accepted about them. The core chooses the next step from that.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Iterable
from dataclasses import asdict
from typing import Any

from sase.agent.hijack import ledger
from sase.core.machine_restart_facade import next_restart_action
from sase.reboot._pause_stop import hold_observation
from sase.reboot.facts import JudgedTurn, pause_hijack_id
from sase.reboot.records import UnreadableRecord
from sase.reboot.state import RebootState, Turn

_log = logging.getLogger(__name__)

type _Json = dict[str, Any]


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
        self._shown = {t.turn: t.verdict["verdict"] for t in agreed}
        self._accepted = [
            self._candidate(t) for t in agreed if t.verdict["verdict"] == "needs_user"
        ]
        self.turns: dict[str, JudgedTurn] = {}
        """The newest look, by turn directory."""

    def see(self, turns: Iterable[JudgedTurn]) -> list[JudgedTurn]:
        """Take in a fresh look. Return what the person has not been told yet."""
        self.turns = {judged.turn.turn_dir: judged for judged in turns}
        news = []
        for judged in self.turns.values():
            turn, verdict = judged.turn, judged.verdict["verdict"]
            if verdict == "finish_first":
                self._finishing.setdefault(turn, self._now())
            else:
                self._finishing.pop(turn, None)
            if self._shown.get(turn) != verdict:
                self._shown[turn] = verdict
                news.append(judged)
        return news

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
