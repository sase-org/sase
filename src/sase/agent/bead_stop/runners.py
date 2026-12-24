"""Stop one agent process that works, waits or queues for a canceled bead.

:func:`stop_runner` saves the turn's work, checks it a last time, signals it,
makes sure that it is dead, and records that. The check and the signal happen
under :func:`~sase.turns.finish_boundary.finish_boundary`. A turn that already
finishes, or that a person is taking over, therefore gets no signal, and one
that got the signal can no longer begin a commit.

Everything can be repeated, by this process or by another one after a crash.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace

from sase.agent.bead_cancel import canceled_bead_reason
from sase.agent.bead_stop.inspection import standing
from sase.agent.bead_stop.preserve import (
    SaveResult,
    finish_save,
    prepare_save,
    undo_save,
)
from sase.agent.bead_stop.report import AgentOutcome
from sase.agent.bead_stop.settle import record_stopped, surviving_processes
from sase.agent.bead_stop.stop_intent import STOP_SOURCE, StopIntent, stop_facts
from sase.agent.bead_stop.targets import TurnTarget, recheck_target
from sase.agent.bead_stop.turn_facts import ProjectMarkers, TurnFacts, read_turn

#: How long a killed process may take to disappear.
_AFTER_KILL_SECONDS = 2.0
_POLL_SECONDS = 0.2

_logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class StopResult:
    """How one runner stands after an attempt to stop it."""

    outcome: AgentOutcome
    """``running`` means that it has to be tried again; ``reason`` says why."""

    reason: str | None = None
    survivor_pids: tuple[int, ...] = ()
    save: SaveResult | None = None
    """What happened to its unfinished work, if that was looked at."""


def stop_runner(target: TurnTarget, *, deadline: float | None = None) -> StopResult:
    """Stop the runner of *target* because its bead was canceled.

    *deadline* is a ``time.monotonic()`` value. After it nobody is told to stop
    any more, and nobody waits for a process to exit. It never shortens the time
    a process gets to exit by itself, so the next call has to go on if it is too
    close. Saving large files can still take longer.

    Gates and monitors are no runners, and are refused.
    """
    identity = target.turn.identity
    if identity.gate_id is not None or identity.monitor_id is not None:
        raise ValueError(f"{target.turn.name} is a gate or a monitor, not a runner")
    try:
        return _stop(target, deadline)
    except Exception as exc:  # noqa: BLE001 - one turn must not end the pass.
        _logger.warning("Could not stop %s", identity.artifacts_dir, exc_info=True)
        return StopResult("running", f"it could not be stopped: {exc}")


def _stop(target: TurnTarget, deadline: float | None) -> StopResult:
    checked = recheck_target(target)
    if checked.target is None:
        return StopResult("running", checked.reason)
    target = checked.target
    turn = target.turn
    if turn.stopping and _is_covered(target) and _was_told(turn):
        return _finish(target, deadline)
    if target.verdict.kind != "stop":
        return _spared(target)
    refusal = _unknown_process(turn)
    if refusal is not None:
        return StopResult("running", refusal)
    if deadline is not None and time.monotonic() >= deadline:
        return StopResult("running", "there was no time left to stop it")

    prepared = prepare_save(target)
    if not prepared.ok:
        return StopResult("running", prepared.reason, save=prepared)
    try:
        spared = _signal(target)
    except Exception as exc:  # noqa: BLE001 - the hold has to be undone.
        spared = StopResult("running", f"it could not be signalled: {exc}")
    if spared is None:
        return _finish(target, deadline)
    undone = undo_save(turn.identity)
    # If it cannot be undone, the turn ended meanwhile and left its workspace
    # to the save.
    return replace(spared, save=undone if undone.ok else finish_save(turn.identity))


def _signal(target: TurnTarget) -> StopResult | None:
    """Check the turn a last time and tell it to stop.

    Returns ``None`` once it was told, else how it stands instead. A wait whose
    process is gone has nobody to signal, and is only recorded.
    """
    from sase.agent.user_kill import request_user_kill
    from sase.agent._user_kill_intent import (
        withdraw_bead_cancel_intent,
        write_user_kill_intent,
    )
    from sase.agent._user_kill_tree import agent_process_tree
    from sase.turns.finish_boundary import finish_boundary

    before = target.turn.identity
    tree = (
        agent_process_tree(before.pid, artifacts_dir=before.artifacts_dir)
        if before.pid is not None and target.turn.alive
        else {}
    )
    with finish_boundary():
        checked = recheck_target(target)
        if checked.target is None:
            return StopResult("running", checked.reason)
        fresh = checked.target
        if fresh.verdict.kind != "stop":
            return _spared(fresh)
        bead_id, event_id = fresh.verdict.canceled_bead_id, fresh.verdict.close_event_id
        assert bead_id is not None and event_id is not None
        if event_id != target.verdict.close_event_id:
            return StopResult("running", "its bead was canceled again meanwhile")
        refusal = _unknown_process(fresh.turn) or _taken_over(fresh.turn)
        if refusal is not None:
            return StopResult("running", refusal)

        identity = fresh.turn.identity
        turn_dir = identity.artifacts_dir
        reason = f"{canceled_bead_reason(bead_id)}, so its agent was stopped"
        facts = stop_facts(identity.process_identity, bead_id, event_id, tree)
        if identity.pid is None or not fresh.turn.alive:
            written = write_user_kill_intent(
                turn_dir,
                pid=identity.pid or 0,
                source=STOP_SOURCE,
                reason=reason,
                bead_cancel=facts,
            )
            return (
                StopResult("running", "the stop could not be recorded")
                if written is None
                else None
            )
        sent = request_user_kill(
            identity.pid,
            artifacts_dir=turn_dir,
            source=STOP_SOURCE,
            reason=reason,
            wait=False,
            bead_cancel=facts,
        )
        if sent.success and sent.status == "killed":
            return None
        # Nobody was told, so the runner must not take the record for a stop.
        withdraw_bead_cancel_intent(turn_dir)
        return StopResult(
            "running", sent.error or f"it could not be signalled: {sent.status}"
        )


def _finish(target: TurnTarget, deadline: float | None) -> StopResult:
    """See a turn that was told to stop to its end."""
    from sase.axe.run_agent_wait_markers import withdraw_wait_for_bead_cancel

    identity, verdict = target.turn.identity, target.verdict
    # A release that is already on its way must not wake it up any more.
    withdraw_wait_for_bead_cancel(
        identity.artifacts_dir,
        canceled_bead_id=verdict.canceled_bead_id or "",
        close_event_id=verdict.close_event_id or "",
    )
    turn, markers = _read_again(identity.artifacts_dir, identity.project)
    if turn is None or not _same_process(turn, target.turn):
        return StopResult("running", "another turn occupies it now")
    if turn.stop is not None:
        _await_exit(turn, turn.stop, deadline)
        turn, markers = _read_again(identity.artifacts_dir, identity.project)
        if turn is None or not _same_process(turn, target.turn):
            return StopResult("running", "another turn occupies it now")
    survivors = surviving_processes(turn)
    if survivors:
        return StopResult("running", "it is still running", survivors)

    record_stopped(turn, markers)
    saved = finish_save(identity)
    if not saved.ok:
        return StopResult("running", saved.reason, saved.survivor_pids, saved)
    turn, _markers = _read_again(identity.artifacts_dir, identity.project)
    if turn is None:
        return StopResult("running", "its record is gone", save=saved)
    # The bead may be open again, but this turn was stopped all the same.
    over = "hijacked" if turn.hijacked else "settled"
    ended = replace(verdict, kind="leave_alone", reason=over)
    _state, outcome, reason = standing(replace(target, turn=turn, verdict=ended))
    return StopResult(outcome, reason, save=saved)


def _await_exit(turn: TurnFacts, stop: StopIntent, deadline: float | None) -> None:
    """Wait for the turn's processes to exit, and kill what does not.

    They get their full time from the first signal on. A process that would
    have to be killed after *deadline* is left to the next call.
    """
    from sase.agent.user_kill import (
        DEFAULT_TERMINATE_GRACE_SECONDS,
        terminate_agent_processes,
    )

    pid = turn.identity.pid
    if pid is None:
        return
    waited = max(0.0, time.time() - stop.sent_at)
    grace = max(0.0, DEFAULT_TERMINATE_GRACE_SECONDS - waited)
    if deadline is None or time.monotonic() + grace + _AFTER_KILL_SECONDS <= deadline:
        terminate_agent_processes(
            pid,
            artifacts_dir=turn.identity.artifacts_dir,
            grace_seconds=grace,
            post_kill_seconds=_AFTER_KILL_SECONDS,
        )
        return
    while time.monotonic() < deadline and surviving_processes(turn):
        time.sleep(_POLL_SECONDS)


def _unknown_process(turn: TurnFacts) -> str | None:
    """Return why it is not certain which process runs the turn, if it is not."""
    from sase.agent.user_kill import live_verified_agent_pid

    if turn.alive:
        pid = turn.identity.pid
        if pid is None or not live_verified_agent_pid(
            pid, artifacts_dir=turn.identity.artifacts_dir
        ):
            return "its process cannot be told apart from another one"
    elif turn.state not in ("waiting", "queued"):
        return "its process is not known yet"
    return None


def _taken_over(turn: TurnFacts) -> str | None:
    """Return a refusal while a hijack is taking the turn over.

    It reserves its target under the lock that the caller holds, and shows up
    in the turn's own facts only later.
    """
    from sase.agent.hijack.ledger import target_is_reserved
    from sase.agent.hijack.spawn_guard import latch_guard_from_predecessor
    from sase.workflows.utils import get_project_file_path

    guard = latch_guard_from_predecessor(
        project_file=get_project_file_path(turn.identity.project),
        artifacts_dir=turn.identity.artifacts_dir,
    )
    if guard is not None and target_is_reserved(guard.target_key):
        return "a person is taking it over"
    return None


def _spared(target: TurnTarget) -> StopResult:
    _state, outcome, reason = standing(target)
    return StopResult(outcome, reason)


def _is_covered(target: TurnTarget) -> bool:
    """Return whether the cancel still stands, for a turn that may be over."""
    verdict = target.verdict
    return verdict.kind == "stop" or verdict.reason == "settled"


def _was_told(turn: TurnFacts) -> bool:
    return turn.stop is not None and (turn.stop.delivered or not turn.alive)


def _read_again(turn_dir: str, project: str) -> tuple[TurnFacts | None, ProjectMarkers]:
    markers = ProjectMarkers(project)
    return read_turn(turn_dir, markers), markers


def _same_process(now: TurnFacts, before: TurnFacts) -> bool:
    return (now.identity.pid, now.identity.process_identity) == (
        before.identity.pid,
        before.identity.process_identity,
    )


__all__ = ["StopResult", "stop_runner"]
