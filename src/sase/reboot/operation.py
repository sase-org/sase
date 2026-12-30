"""Restart this machine with its working agents paused, or leave it as it was.

:func:`run_reboot` is the whole operation, for the terminal and the TUI alike. It
runs in the thread of its caller, who takes part through a
:class:`~sase.reboot.operation_models.RebootUI`.

Before each step it looks at the machine again, saves what it saw, and asks the
core what is next. Nothing changes before the person has authenticated. From then
until the order, every way out first takes the order out of the helper's reach and
then goes through :func:`~sase.reboot.rollback.roll_back`. If this process dies,
the recovery job does the same.
"""

from __future__ import annotations

import logging
import math
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import suppress
from dataclasses import dataclass, replace
from typing import Any

from sase.agent.hijack import ledger
from sase.core.machine_restart_facade import begin_planned_restart
from sase.reboot._operation_watch import Watch
from sase.reboot.errors import RebootStateMoved, RebootStoreError
from sase.reboot.facts import JudgedTurn
from sase.reboot.helper import RebootHelper, RebootHelperError, start_reboot_helper
from sase.reboot.inventory import live_inventory
from sase.reboot.launch_hold import LaunchHold
from sase.reboot.operation_models import (
    Choice,
    Outcome,
    Question,
    RebootResult,
    RebootUI,
    Stage,
    Step,
    Topic,
)
from sase.reboot.owner import RebootOwned, RebootOwner, own_reboot
from sase.reboot.pause import pause_turn
from sase.reboot.preflight import check_restart
from sase.reboot.preview import display_rows, preview_reboot
from sase.reboot.preview_models import LiveInventory, Preflight, RebootPreview
from sase.reboot.rollback import SHUTDOWN_SECONDS, Rollback, roll_back
from sase.reboot.state import RebootState, Turn
from sase.reboot.status import diagnostic
from sase.reboot.store import RebootStore

_log = logging.getLogger(__name__)

#: How often a cancel, the helper and the hold on launches are checked.
_TICK = 0.1
#: How long a look at the machine is good for while waiting.
_LOOK_SECONDS = 2.0
#: How many looks in a row may be incomplete, as when a file is just replaced.
_INCOMPLETE_LOOKS = 5
_PAUSES_AT_ONCE = 4
#: How often agents are paused before the person is asked whether to go on.
_PAUSE_ROUNDS = 3
#: How long the caller continues agents itself. The recovery job does the rest.
_ROLLBACK_SECONDS = 60.0

_CALLED_OFF = "You called it off."
_HELPER_GONE = "The reboot helper ended early."
_RETRY_OR_PROCEED = (Choice.RETRY, Choice.PROCEED, Choice.CANCEL)
#: The questions of the core, and why they end a restart that nobody can answer.
_QUESTIONS = {
    "ask_finishers": (
        Topic.FINISHERS,
        _RETRY_OR_PROCEED,
        "still finishing, and nobody can say whether to go on",
    ),
    "ask_risks": (
        Topic.RISKS,
        (Choice.PROCEED, Choice.CANCEL),
        "will need you after the restart, and nobody can agree to that",
    ),
    "ask_failures": (
        Topic.FAILURES,
        _RETRY_OR_PROCEED,
        "could not be saved, and nobody can say whether to go on",
    ),
    "ask_retry": (
        Topic.CHURN,
        (Choice.RETRY, Choice.CANCEL),
        "kept working, and nobody can say whether to try again",
    ),
}


@dataclass(frozen=True, slots=True)
class _RebootDeps:
    """The clock and the outside world of a restart, for tests to replace."""

    start_helper: Callable[[], RebootHelper] = start_reboot_helper
    preview: Callable[[RebootStore], RebootPreview] = preview_reboot
    check: Callable[..., Preflight] = check_restart
    inventory: Callable[[RebootState], LiveInventory] = live_inventory
    monotonic: Callable[[], float] = time.monotonic
    sleep: Callable[[float], object] = time.sleep


class _Stop(Exception):
    """The restart does not go ahead."""

    def __init__(
        self, outcome: Outcome, reason: str, problems: tuple[str, ...] = ()
    ) -> None:
        super().__init__(reason)
        self.outcome = outcome
        self.reason = reason
        self.problems = problems


def run_reboot(
    ui: RebootUI,
    *,
    yes: bool = False,
    agreed_preview: RebootPreview | None = None,
    wait_seconds: float = 0.0,
    store: RebootStore | None = None,
    deps: _RebootDeps | None = None,
) -> RebootResult:
    """Preview the restart, and carry it out if that is confirmed.

    *yes* agrees to the preview and nothing else. A caller that already showed
    and confirmed *agreed_preview* supplies it instead, so new work is judged
    against exactly what the person saw. Agents that work get
    *wait_seconds* to finish by themselves before they are paused. If the machine
    does restart, this process normally ends with it and nothing is returned.
    """
    if not math.isfinite(wait_seconds) or wait_seconds < 0:
        raise ValueError("wait_seconds must be a length of time")
    store = store or RebootStore()
    deps = deps or _RebootDeps()
    try:
        preview = agreed_preview
        if preview is None:
            preview = deps.preview(store)
            ui.show(preview)
        if preview.problems:
            return _refused(preview.problems)
        if (
            agreed_preview is None
            and not yes
            and not (ui.interactive and ui.confirm(preview))
        ):
            return RebootResult(Outcome.DECLINED, "Nobody confirmed the restart.")
        with own_reboot(store) as owner:
            return _Operation(owner, ui, deps).run(preview, wait_seconds)
    except RebootOwned:
        return _refused(
            ("Another reboot is already under way. Check sase reboot status.",)
        )
    except RebootStoreError:
        _log.warning("Cannot begin a restart", exc_info=True)
        return _refused(("Cannot use this machine's restart record.",))
    except KeyboardInterrupt:
        return RebootResult(Outcome.CANCELED, _CALLED_OFF)


def _refused(problems: tuple[str, ...]) -> RebootResult:
    return RebootResult(
        Outcome.REFUSED, "This machine cannot restart now.", problems=problems
    )


class _Operation:
    """One restart, by the one process that owns it."""

    def __init__(self, owner: RebootOwner, ui: RebootUI, deps: _RebootDeps) -> None:
        self._owner = owner
        self._store = owner.store
        self._ui = ui
        self._deps = deps
        self._id = f"planned-{uuid.uuid4().hex}"
        self._helper: RebootHelper | None = None
        self._hold: LaunchHold | None = None
        self._watch: Watch
        self._rounds = 0
        self._interrupted = False
        self._ordered = False

    def run(self, preview: RebootPreview, wait_seconds: float) -> RebootResult:
        try:
            self._require_ready()
            self._authenticate()
            self._begin(preview, wait_seconds)
            while not self._advance():
                pass
            stop = self._await_shutdown()
        except _Stop as stopped:
            stop = stopped
        except KeyboardInterrupt:
            stop = _Stop(Outcome.CANCELED, _CALLED_OFF)
        except Exception:
            _log.exception("The restart failed")
            stop = _Stop(Outcome.FAILED, "The reboot command failed.")
        except BaseException:
            # Whoever ends this process while the machine goes down cancels
            # nothing. The helper is left alone too, as it may still be at work.
            if not self._ordered:
                self._call_off(_Stop(Outcome.CANCELED, "The reboot command ended."))
            raise
        return self._call_off(stop)

    # --- Up to the first change ---------------------------------------------

    def _require_ready(self, restart_id: str | None = None) -> None:
        check = self._deps.check(self._store, restart_id=restart_id)
        if check.problems:
            raise _Stop(
                Outcome.REFUSED if restart_id is None else Outcome.FAILED,
                "This machine cannot restart now.",
                check.problems,
            )

    def _authenticate(self) -> None:
        self._check()
        self._emit(Stage.AUTHENTICATING)
        try:
            with self._ui.authentication():
                self._helper = self._deps.start_helper()
                self._helper.wait_ready(self._ui.canceled)
        except RebootHelperError as error:
            if self._ui.canceled():
                raise _Stop(Outcome.CANCELED, _CALLED_OFF) from error
            raise _Stop(Outcome.FAILED, str(error)) from error

    def _begin(self, preview: RebootPreview, wait_seconds: float) -> None:
        """Record the restart and the agents it finds, and hold back new ones."""
        # Entering a password takes long enough for the machine to change.
        self._require_ready()
        # A first boot is only noted. Any other new boot was refused just now.
        state = self._store.observe_boot()
        turns = self._look_at(state)
        self._check()
        previous = None if state.record is None else state.record["restart_id"]
        with self._store.change(previous) as change:
            locked = change.state
            if locked.unhandled_boot_ids:
                raise RebootStateMoved("an earlier boot is not recovered yet")
            change.begin_restart(
                begin_planned_restart(
                    restart_id=self._id,
                    host=locked.host,
                    boot_id=locked.boot.boot_id,
                    at=time.time(),
                    previous=locked.record,
                )
            )
            events, listed = _news(change.state, turns)
            change.advance(events, turns=listed)
        hold = LaunchHold(self._owner, self._id)
        hold.arm()
        self._hold = hold
        self._watch = Watch(
            preview.turns, worker_wait=wait_seconds, monotonic=self._deps.monotonic
        )

    # --- Up to the order ----------------------------------------------------

    def _advance(self) -> bool:
        """Take the next step. Return whether that was the order."""
        self._pulse()
        action = self._next()
        match action["action"]:
            case "wait":
                turns = action.get("turns")
                self._emit(
                    Stage.WAITING,
                    self._busy() if turns is None else turns,
                    seconds=float(action["seconds"]),
                )
                self._sleep(min(float(action["seconds"]), _LOOK_SECONDS))
            case "pause":
                self._begin_pausing()
                if action["keys"]:
                    self._rounds += 1
                    self._pause([self._watch.turns[key] for key in action["keys"]])
            case "ready_to_order":
                return self._order()
            case "rescan":
                pass
            case question if question in _QUESTIONS:
                self._ask(action)
            case _:
                raise self._cannot_go_on()
        return False

    def _next(self) -> Mapping[str, Any]:
        """Look at the machine, save what is there, and ask the core."""
        state = self._read()
        turns = self._look_at(state)
        if _news(state, turns)[0]:
            with self._store.change(self._id) as change:
                events, listed = _news(change.state, turns)
                change.advance(events, turns=listed)
        if news := self._watch.see(turns):
            self._emit(Stage.CHANGED, news)
        # The core would have the person decide about something that settles itself.
        starting, seconds = self._watch.starting()
        if starting:
            return {"action": "wait", "seconds": seconds, "turns": starting}
        action = self._decide(self._ui.interactive)
        if action["action"] == "ready_to_order":
            leaving, seconds = self._watch.leaving()
            if leaving:
                return {"action": "wait", "seconds": seconds, "turns": leaving}
        return action

    def _decide(self, interactive: bool) -> Mapping[str, Any]:
        return self._watch.next_step(
            self._read(),
            interactive=interactive,
            churned=self._rounds >= _PAUSE_ROUNDS,
        )

    def _cannot_go_on(self) -> _Stop:
        """Say why the core calls it off."""
        if not self._ui.interactive:
            action = self._decide(True)
            if action["action"] in _QUESTIONS:
                names = ", ".join(row.name for row in display_rows(self._asked(action)))
                why = _QUESTIONS[action["action"]][2]
                return _Stop(Outcome.CANCELED, f"Not settled: {names} — {why}.")
        return _Stop(Outcome.FAILED, "Cannot confirm what became of a paused agent.")

    def _busy(self) -> list[JudgedTurn]:
        return [
            judged
            for judged in self._watch.turns.values()
            if judged.verdict["verdict"] in {"finish_first", "pause"}
        ]

    def _look_at(self, state: RebootState) -> tuple[JudgedTurn, ...]:
        """Return the live agents. An incomplete list is not an answer."""
        for _ in range(_INCOMPLETE_LOOKS):
            inventory = self._deps.inventory(state)
            if not inventory.problems:
                return inventory.turns
            self._sleep(_LOOK_SECONDS)
        raise _Stop(
            Outcome.FAILED, "Cannot see all of the local work.", inventory.problems
        )

    def _read(self) -> RebootState:
        self._owner.check()
        state = self._store.read()
        record = state.record if state else None
        if (
            state is None
            or record is None
            or record["restart_id"] != self._id
            or record["state"] not in {"preparing", "pausing"}
        ):
            raise RebootStateMoved("something else changed the restart")
        return state

    # --- Asking the person --------------------------------------------------

    def _ask(self, action: Mapping[str, Any]) -> None:
        topic, choices, _ = _QUESTIONS[action["action"]]
        asked = self._asked(action)
        choice = self._ui.choose(
            Question(topic, display_rows(asked), choices), self._has_ended
        )
        self._pulse()
        if choice is Choice.CANCEL or choice not in choices:
            raise _Stop(Outcome.CANCELED, _CALLED_OFF)
        keys = [judged.turn.turn_dir for judged in asked]
        match topic, choice:
            case Topic.FINISHERS, Choice.RETRY:
                self._watch.extend(keys)
            case ((Topic.FINISHERS | Topic.RISKS), Choice.PROCEED):
                self._watch.accept(keys)
            case Topic.FAILURES, Choice.RETRY:
                self._pause(asked)
            case Topic.FAILURES, Choice.PROCEED:
                for judged, hold in zip(asked, action["holds"], strict=True):
                    # This checks once more that it is what the person saw. If it
                    # is not, the next look asks again.
                    pause_turn(self._store, self._id, judged.turn, accept_unsaved=hold)
            case Topic.CHURN, Choice.RETRY:
                self._rounds = 0

    def _asked(self, action: Mapping[str, Any]) -> list[JudgedTurn]:
        """Return the turns that a question of the core is about."""
        if action["action"] == "ask_retry":
            return [t for t in self._busy() if t.verdict["verdict"] == "pause"]
        if action["action"] != "ask_failures":
            return [self._watch.turns[key] for key in action["keys"]]
        # These have stopped, so only the record still knows them.
        state = self._read()
        asked = []
        for hold in action["holds"]:
            key = hold["turn_dir"]
            save = (ledger.load_record(hold["hijack_id"]) or {}).get("save_result")
            text = diagnostic((save or {}).get("reason")) or "the reason is unknown"
            asked.append(_unsaved(state.turns[key], state.agent_row(key)["name"], text))
        return asked

    # --- Pausing ------------------------------------------------------------

    def _begin_pausing(self) -> None:
        with self._store.change(self._id) as change:
            record = change.state.record
            if record and record["state"] == "preparing":
                change.advance([{"event": "pausing_began"}])

    def _pause(self, targets: Sequence[JudgedTurn]) -> None:
        """Pause *targets* side by side. Return, or raise, once none is under way."""
        self._emit(Stage.PAUSING, targets, total=len(targets))
        saved = 0
        pool = ThreadPoolExecutor(_PAUSES_AT_ONCE, thread_name_prefix="reboot-pause")
        try:
            left = {
                pool.submit(pause_turn, self._store, self._id, judged.turn): judged
                for judged in targets
            }
            while left:
                self._pulse()
                ended, _ = wait(left, timeout=_TICK, return_when=FIRST_COMPLETED)
                for future in ended:
                    judged, paused = left.pop(future), future.result()
                    if paused.custody and paused.work_saved:
                        saved += 1
                        self._emit(
                            Stage.SAVED, [judged], done=saved, total=len(targets)
                        )
                        continue
                    text = diagnostic(paused.reason) or "it could not be paused"
                    self._emit(
                        Stage.NOT_SAVED,
                        [_unsaved(judged.turn, judged.name, text)],
                        done=saved,
                        total=len(targets),
                    )
        except BaseException:
            # Pauses that are under way can take a while. The order must not.
            self._disarm()
            raise
        finally:
            self._collect(pool)

    def _collect(self, pool: ThreadPoolExecutor) -> None:
        """Start no more pauses, and wait for those under way, whatever happens.

        Nobody else may touch the restart while one of them still changes it.
        """
        while True:
            try:
                pool.shutdown(wait=True, cancel_futures=True)
                return
            except KeyboardInterrupt:
                self._interrupted = True

    # --- The order and after ------------------------------------------------

    def _order(self) -> bool:
        """Order the reboot, unless one more look says otherwise."""
        assert self._helper is not None
        self._require_ready(self._id)
        if self._next()["action"] != "ready_to_order":
            return False
        self._pulse()
        self._owner.check()
        with self._store.change(self._id, durable=True) as change:
            change.advance([{"event": "reboot_ordered"}])
        self._check()
        # An interrupt can arrive when the order is out already. Only the helper
        # knows better, by refusing it.
        self._ordered = True
        try:
            self._helper.order()
        except RebootHelperError as error:
            self._ordered = False
            raise _Stop(Outcome.FAILED, _HELPER_GONE) from error
        except KeyboardInterrupt:
            pass
        return True

    def _await_shutdown(self) -> _Stop:
        """Wait for the end. Return why it did not come.

        The person cannot cancel here, and losing the terminal means nothing.
        """
        assert self._helper is not None
        deadline = self._deps.monotonic() + SHUTDOWN_SECONDS
        told = False
        while True:
            try:
                if not told:
                    told = True
                    with suppress(Exception):
                        self._emit(Stage.REBOOTING)
                if self._has_restarted():
                    return _Stop(Outcome.RESTARTED, "The machine restarted.")
                # A signal may come from the shutdown itself, so that says nothing.
                if (self._helper.poll() or 0) > 0:
                    return _Stop(Outcome.FAILED, "The reboot was refused.")
                left = deadline - self._deps.monotonic()
                if left <= 0:
                    return _Stop(Outcome.FAILED, "The machine did not restart.")
                self._deps.sleep(min(left, _TICK))
            except KeyboardInterrupt:
                continue

    def _has_restarted(self) -> bool:
        try:
            state = self._store.read()
            boot = self._store.current_boot()
        except RebootStoreError:
            return False
        ended = (
            (state.record_of(self._id) or {}).get("ended_boot_id") if state else None
        )
        return ended is not None and ended != boot.boot_id

    # --- Calling it off -----------------------------------------------------

    def _call_off(self, stop: _Stop) -> RebootResult:
        """Undo what was done so far. This can fail, but it always says so."""
        self._disarm()
        result = RebootResult(stop.outcome, stop.reason, stop.problems)
        if stop.outcome is Outcome.RESTARTED:
            return replace(result, started=True, restart_id=self._id)
        try:
            state = self._store.read()
            if state is None or state.record_of(self._id) is None:
                return result
            with suppress(Exception):
                self._emit(Stage.CANCELING)
            result = replace(result, rollback=self._roll_back(stop.reason))
        except RebootStateMoved:
            if self._has_restarted():
                result = RebootResult(Outcome.RESTARTED, "The machine restarted.")
            else:
                _log.warning("Something else took over the restart", exc_info=True)
        except (Exception, KeyboardInterrupt):
            # What is saved lets the recovery job go on.
            _log.warning("Cannot call off the restart", exc_info=True)
        return replace(result, started=True, restart_id=self._id)

    def _roll_back(self, reason: str) -> Rollback:
        deadline = self._deps.monotonic() + _ROLLBACK_SECONDS
        results: dict[str, Any] = {}
        while True:
            left = deadline - self._deps.monotonic()
            done = roll_back(self._owner, self._id, reason=reason, seconds=left)
            results |= {result.turn_dir: result for result in done.results}
            done.results = list(results.values())
            if done.finished:
                return done
            try:
                self._deps.sleep(_LOOK_SECONDS)
            except KeyboardInterrupt:
                return done
            if self._deps.monotonic() >= deadline:
                return done

    def _disarm(self) -> None:
        """Make sure that the order cannot be given any more. Safe to repeat."""
        if self._helper is None:
            return
        while True:
            try:
                self._helper.close()
                return
            except KeyboardInterrupt:
                self._interrupted = True
            except Exception:
                # It closes the pipe first, and that alone disarms it.
                _log.warning("Cannot clean up the reboot helper", exc_info=True)
                return

    # --- While anything goes on ---------------------------------------------

    def _pulse(self) -> None:
        """Keep other agents back, and raise if the restart cannot go ahead."""
        self._renew()
        self._check()

    def _check(self) -> None:
        if self._interrupted or self._ui.canceled():
            raise _Stop(Outcome.CANCELED, _CALLED_OFF)
        if self._helper is not None and not self._helper.is_alive():
            raise _Stop(Outcome.FAILED, _HELPER_GONE)

    def _has_ended(self) -> bool:
        """Tell a waiting question whether its answer still matters."""
        try:
            self._pulse()
        except _Stop:
            return True
        return False

    def _renew(self) -> None:
        if self._hold is None:
            return
        try:
            self._hold.renew()
        except (OSError, RuntimeError, ValueError):
            # An agent that starts now is found by the next look.
            _log.warning("Cannot keep holding back new agents", exc_info=True)

    def _sleep(self, seconds: float) -> None:
        end = self._deps.monotonic() + seconds
        while (left := end - self._deps.monotonic()) > 0:
            self._pulse()
            self._deps.sleep(min(left, _TICK))

    def _emit(
        self, stage: Stage, turns: Iterable[JudgedTurn] = (), **details: Any
    ) -> None:
        rows = display_rows(turns)
        self._ui.progress(Step(stage, rows, **details))


def _news(
    state: RebootState, turns: Iterable[JudgedTurn]
) -> tuple[list[dict[str, Any]], list[Turn]]:
    """Return the events that bring the rows of *turns* up to date, and their turns.

    An agent that the restart began to stop keeps its row and its original turn.
    """
    assert state.record is not None
    events, listed = [], []
    for judged in turns:
        verdict, turn = judged.verdict, judged.turn
        row = state.record["agents"].get(turn.turn_dir)
        if row is not None and (
            row["state"] != "listed"
            or (
                state.turns[turn.turn_dir] == turn
                and row["name"] == judged.name
                and (row["before"], row["reason"], row["text"])
                == (verdict["verdict"], verdict["reason"], verdict["text"])
            )
        ):
            continue
        events.append(
            {"event": "agent_listed", "verdict": verdict, "name": judged.name}
        )
        listed.append(turn)
    return events, listed


def _unsaved(turn: Turn, name: str | None, text: str) -> JudgedTurn:
    verdict = {
        "key": turn.turn_dir,
        "verdict": "unsaved",
        "reason": "work_not_saved",
        "text": text,
    }
    return JudgedTurn(turn, name, verdict)


__all__ = ["run_reboot"]
