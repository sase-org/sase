"""Stop the gate or monitor of a canceled bead.

Neither has a provider process. A gate is canceled through its own API, and
nothing is ever signalled for it: the process on its claim is its creator's, and
the one that decides it belongs to a person. A monitor is stopped through its
supervisor. What cannot be taken back is left to whoever carries it out: an
accepted answer, a commit the host has started, an epic that is being created.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from sase.agent.bead_cancel import canceled_bead_reason, names_canceled_bead
from sase.agent.bead_stop.preserve import (
    SaveResult,
    finish_save,
    prepare_save,
    undo_save,
)
from sase.agent.bead_stop.targets import TurnTarget, recheck_target
from sase.agent.bead_stop.turn_facts import (
    MONITOR_CANCELED_FIELD,
    ProjectMarkers,
    TurnFacts,
    read_turn,
)

type StopStatus = Literal["stopped", "ended", "finishing", "left_alone", "pending"]
"""How far a stop came.

- ``stopped``: it is over because of the cancel, and its work is saved.
- ``ended``: it was over in another way first, and its work is saved.
- ``finishing``: it is left to finish. Look again later.
- ``left_alone``: the cancel no longer covers it.
- ``pending``: it is not proven stopped, or its work is not safe yet. Try again.
"""

_logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class MemberStop:
    """What came of stopping one gate or monitor."""

    status: StopStatus
    reason: str | None = None
    survivor_pids: tuple[int, ...] = ()
    """What still runs, if that is known to be why it is pending."""

    save: SaveResult | None = None
    """What became of its unfinished work, once that was looked at."""

    touched: bool = False
    """It was asked to stop, so its workspace has to stay held until it did."""


def stop_member(target: TurnTarget) -> MemberStop:
    """Stop the gate or monitor in *target* if its bead is still canceled.

    Can be repeated, also after a crash anywhere in between. It holds no lock
    that a gate or monitor needs to settle, and waits about half a minute for a
    monitor to stop. Raises ``ValueError`` for an ordinary agent turn.
    """
    identity = target.turn.identity
    if identity.gate_id is None and identity.monitor_id is None:
        raise ValueError(f"{identity.artifacts_dir} is neither a gate nor a monitor")
    try:
        return _stop(target)
    except Exception as exc:  # noqa: BLE001 - any doubt is left to a later pass.
        _logger.warning("Could not stop %s", identity.artifacts_dir, exc_info=True)
        return MemberStop("pending", f"it could not be stopped: {exc}")


def _stop(target: TurnTarget) -> MemberStop:
    checked = _check(target)
    if isinstance(checked, MemberStop):
        # An earlier call may have died while it held the workspace.
        return checked if checked.status == "pending" else _undo(target, checked)
    if checked.turn.settled:
        return _finish(checked)
    if _is_being_created(checked.turn):
        return MemberStop("pending", "its gate is still being created")
    prepared = prepare_save(checked)
    if not prepared.ok:
        return MemberStop("pending", prepared.reason)

    # Saving can take a while. Look again right before anything is stopped.
    again = _check(checked)
    if isinstance(again, MemberStop):
        return _undo(checked, again)
    if not again.turn.settled:
        reason = canceled_bead_reason(again.verdict.canceled_bead_id or "")
        act = _cancel_gate if again.turn.identity.gate_id else _stop_monitor
        refused = act(again.turn, reason)
        if refused is not None:
            return refused if refused.touched else _undo(again, refused)
    return _finish(again)


def _check(target: TurnTarget) -> TurnTarget | MemberStop:
    """Return *target* as it is now, or why nothing may be done to it."""
    again = recheck_target(target)
    if again.target is None:
        return MemberStop("pending", again.reason)
    verdict, turn = again.target.verdict, again.target.turn
    if verdict.reason == "settled":
        return again.target
    if verdict.kind == "let_finish":
        return MemberStop("finishing", "it is already finishing")
    if verdict.kind != "stop":
        return MemberStop("left_alone", verdict.reason)
    if turn.may_finish is not None:
        return MemberStop("finishing", turn.may_finish)
    return again.target


def _finish(target: TurnTarget) -> MemberStop:
    """Make sure that nothing of an ended member runs, and save its work."""
    from sase.monitor.leftovers import end_leftovers, joined_run_error

    identity = target.turn.identity
    turn = _read(target.turn)
    if not turn.settled:
        return MemberStop("pending", "it has not ended yet", touched=True)
    if identity.monitor_id is not None:
        survivors = end_leftovers(identity.artifacts_dir, turn.meta)
        if survivors:
            reason = "some of its command's processes are still running"
            return MemberStop("pending", reason, survivors, touched=True)
        error = joined_run_error(turn.meta, stop=True)
        if error is not None:
            return MemberStop("pending", error, touched=True)
    save = finish_save(identity)
    if not save.ok:
        return MemberStop("pending", save.reason, save.survivor_pids, save, True)
    stopped = names_canceled_bead(
        turn.end_reason, target.verdict.canceled_bead_id or ""
    )
    return MemberStop("stopped" if stopped else "ended", turn.end_reason, save=save)


def _undo(target: TurnTarget, result: MemberStop) -> MemberStop:
    """Take back the hold on a member that nobody asked to stop."""
    if undo_save(target.turn.identity).ok:
        return result
    # It ended by itself meanwhile, and left its workspace to the hold.
    save = finish_save(target.turn.identity)
    return replace(result, status=result.status if save.ok else "pending", save=save)


def _read(turn: TurnFacts) -> TurnFacts:
    identity = turn.identity
    current = read_turn(identity.artifacts_dir, ProjectMarkers(identity.project))
    if current is None or not identity.still_holds(current.identity):
        raise RuntimeError("another turn occupies its directory now")
    return current


# --- Gates ---------------------------------------------------------------------------


def _is_being_created(turn: TurnFacts) -> bool:
    """Return whether somebody is creating a gate in the same session.

    Its claim is on the move until then, so it must not be held.
    """
    from sase.gate_turn.lane_lock import try_gate_lane_lock

    lane = turn.meta.get("agent_session")
    if turn.identity.gate_id is None or not isinstance(lane, str) or not lane:
        return False
    with try_gate_lane_lock(turn.identity.project, lane) as is_free:
        return not is_free


def _cancel_gate(turn: TurnFacts, reason: str) -> MemberStop | None:
    """Cancel a gate; return why that was refused, or ``None`` once it is over."""
    from sase.gate_turn.cancel import cancel_gate_turn
    from sase.gate_turn.store import read_gate_turn_marker

    identity = turn.identity
    gate = read_gate_turn_marker(identity.project, identity.artifacts_dir)
    if gate is None or gate.gate_id != identity.gate_id:
        return MemberStop("pending", "its gate could not be read")
    # The cancel is durable before the gate settles. Whatever fails after that
    # leaves a gate that a later pass settles the same way.
    if cancel_gate_turn(gate, reason=reason, bead_canceled=True).is_terminal:
        return None
    answered = _read(turn).may_finish
    if answered is not None:
        return MemberStop("finishing", answered)
    return MemberStop("pending", "its gate is still being created")


# --- Monitors ------------------------------------------------------------------------


def _stop_monitor(turn: TurnFacts, reason: str) -> MemberStop | None:
    """Stop a monitor; return why it still runs, or ``None`` once it is over."""
    from sase.axe.run_agent_helpers_artifacts import update_meta_fields
    from sase.monitor.exact_stop import stop_current_monitor
    from sase.monitor.store import read_monitor_marker

    identity = turn.identity
    directory = identity.artifacts_dir
    monitor = read_monitor_marker(identity.project, directory)
    if monitor is None or monitor.monitor_id != identity.monitor_id:
        return MemberStop("pending", "its monitor could not be read")
    if turn.meta.get("monitor_state") == "staged" and (
        monitor.monitor_state != "running"
    ):
        return _discard_unstarted(turn, reason)

    # Recorded first, so that whoever settles the monitor knows why it ended.
    update_meta_fields(directory, {MONITOR_CANCELED_FIELD: reason})
    stop = stop_current_monitor(monitor)
    if stop.success:
        return None
    if stop.identity_error:
        _forget_reason(directory, reason)
        return MemberStop("pending", stop.error)
    current = _read(turn)
    if current.may_finish is not None:
        _forget_reason(directory, reason)
        return MemberStop("finishing", current.may_finish)
    return MemberStop("pending", stop.error, stop.survivors, touched=True)


def _forget_reason(directory: str, reason: str) -> None:
    """Remove the reason again from a monitor that was not asked to stop."""
    from sase.core.agent_meta_update import update_agent_meta_locked

    def forget(meta: dict[str, object]) -> None:
        if meta.get(MONITOR_CANCELED_FIELD) == reason:
            del meta[MONITOR_CANCELED_FIELD]

    update_agent_meta_locked(directory, forget)


def _discard_unstarted(turn: TurnFacts, reason: str) -> MemberStop | None:
    """Drop a monitor that its starter staged and the host has yet to start.

    Starting it takes the same lock, so it either starts first or not at all.
    """
    from sase.agent.staged_handoff import acquire_adoption_lock, read_staged_handoff
    from sase.axe.run_agent_exec_staged_monitor import discard_canceled_stage_locked
    from sase.monitor.start_stage_cleanup import cleanup_staged_monitor

    directory = turn.identity.artifacts_dir
    starter = turn.meta.get("monitor_starter_artifacts_dir")
    if not isinstance(starter, str) or not Path(starter).is_dir():
        cleanup_staged_monitor(directory, canceled_reason=reason)
        return None
    with acquire_adoption_lock(Path(starter), blocking=False) as is_free:
        if not is_free:
            return MemberStop("pending", "the host is deciding whether to start it")
        if _read(turn).meta.get("monitor_state") != "staged":
            return MemberStop("pending", "it has just been started")
        handoff = read_staged_handoff(starter)
        if handoff is None:
            starting = read_turn(starter, ProjectMarkers(turn.identity.project))
            if starting is not None and starting.alive:
                return MemberStop("pending", "it is still being staged")
            cleanup_staged_monitor(
                directory, handoff_lock_held=True, canceled_reason=reason
            )
        elif handoff["payload"].get("monitor_id") == turn.identity.monitor_id:
            discard_canceled_stage_locked(starter, reason)
        else:
            return MemberStop("pending", "its starter handed over to something else")
    return None


__all__ = ["MemberStop", "StopStatus", "stop_member"]
