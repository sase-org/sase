"""Transfer a working turn from restart protection to a verified hijack hold.

Use the same operation before an agreed restart and after a boot. Startup
rejudges the returned hold with the user's recovery settings. A planned
caller gets an agent_paused checkpoint only after successful readback, so
canceling the restart can use the ordinary continuation service too.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sase.ace.patch import patch_lock
from sase.agent.hijack import ledger
from sase.agent.hijack._stop_evidence import attach_evidence, collect_stop_evidence
from sase.agent.hijack._stop_models import StopDeps
from sase.agent.hijack.locks import acquire_hijack_lock
from sase.core.machine_restart_facade import judge_restart_hold
from sase.notification_gates.durability import file_lock
from sase.reboot._pause_stop import (
    check_paused_member,
    stop_for_pause,
    verified_hold_observation,
)
from sase.reboot.facts import pause_facts, pause_hijack_id
from sase.reboot.state import RebootState, Turn
from sase.reboot.store import RebootStore
from sase.workspace_provider.snapshot_readback import verify_workspace_snapshots

_log = logging.getLogger(__name__)

type _Json = dict[str, Any]


@dataclass(frozen=True, slots=True)
class _PauseResult:
    """A failed save still has custody. A failed stop has no hold to resume."""

    custody: bool
    work_saved: bool
    reason: str
    hijack_id: str | None = None
    revision: int | None = None
    hold: _Json | None = None


def pause_turn(
    store: RebootStore,
    restart_id: str,
    turn: Turn,
    *,
    accept_unsaved: Mapping[str, Any] | None = None,
) -> _PauseResult:
    """Pause *turn* exactly once for the current restart. Call outside store locks.

    Supply the original Turn, including its pre-pin claim, on every retry.
    A recovering restart may be completing a transfer begun by an earlier
    one. That first restart's ID remains on the ledger and both markers.

    A failed save remains retryable. Pass its exact displayed hold in
    *accept_unsaved* to checkpoint it without another stop or snapshot.
    During cancellation, retry an unfinished transfer with no answer.
    If readback still fails, the workspace waits for a manual resume.
    """
    hijack_id = None
    try:
        origin = (
            _checkpoint(store, restart_id, turn)
            if accept_unsaved is None
            else restart_id
        )
        # Deterministic even if the process died between the target slot
        # reservation and exclusive record creation. Only calls for this
        # pause serialize across the stop and the slower offline readback.
        hijack_id = pause_hijack_id(origin, turn.turn_dir)
        lock = ledger.hijack_record_path(hijack_id).with_suffix(".pause.lock")
        with file_lock(lock, timeout=10.0):
            state = store.read()
            if state is None or _origin(state, restart_id, turn) != origin:
                raise ValueError("the restart changed before the stop")
            if accept_unsaved is not None:
                held = ledger.load_record(hijack_id)
                if (
                    not held
                    or held["state"] != "held"
                    or held["hijack_id"] != hijack_id
                ):
                    raise ValueError("the failed save no longer has custody")
                return _publish(
                    store, restart_id, turn, state, held, None, dict(accept_unsaved)
                )
            existing = state.agent_row(turn.turn_dir).get("hold")
            if existing and (
                existing["hijack_id"] != hijack_id or not ledger.load_record(hijack_id)
            ):
                raise ValueError(
                    "the recorded hold is missing or belongs to another pause"
                )
            try:
                target, record = stop_for_pause(state, turn, origin, hijack_id)
            except ValueError as refusal:
                # An untouched or finished turn must not prevent cancellation.
                # Leave any partial stop with its original checkpoint.
                current = ledger.load_record(hijack_id)
                if current is None or current["state"] == "finished_first":
                    _not_stopped(store, restart_id, turn, str(refusal))
                raise
            if record["state"] == "stopping":
                try:
                    evidence = collect_stop_evidence(target, deps=StopDeps())
                    attach_evidence(hijack_id, evidence)
                    record.update(evidence)
                except Exception:
                    _log.warning(
                        "Could not collect pause activity for %s",
                        hijack_id,
                        exc_info=True,
                    )
            result = None
            if state.agent_row(turn.turn_dir)["state"] == "pausing":
                result = recheck_pause_save(record)
            return _publish(store, restart_id, turn, state, record, result)
    except Exception as error:
        # Keep the checkpoint and partial custody for a later pass. No
        # exception authorizes a launch or a release.
        _log.warning("Could not pause %s: %s", turn.turn_dir, error)
        current = ledger.load_record(hijack_id) if hijack_id else None
        return _PauseResult(
            False,
            False,
            str(error) or "pause failed",
            (current or {}).get("hijack_id"),
            (current or {}).get("revision"),
        )


def recheck_pause_save(record: _Json) -> _Json | None:
    """Read back the workspace again. Return only changes to the save evidence.

    A retry with identical evidence must not bump the revision and invalidate
    consent. The caller must still recheck custody before using the result.
    """
    save = record.get("save_result") or {}
    try:
        result = verify_workspace_snapshots(record).as_save_result()
    except Exception as error:
        result = {
            "state": "failed",
            "reason": str(error) or "snapshot verification failed",
            "snapshots": save.get("snapshots", []),
        }
    if all(save.get(key) == value for key, value in result.items()):
        return None
    return result


def _checkpoint(store: RebootStore, restart_id: str, turn: Turn) -> str:
    """Record the attempt before touching any target slot, claim or process."""
    key = turn.turn_dir
    with store.change(restart_id) as change:
        state = change.state
        record = state.record
        if not record or not restart_id.strip():
            raise ValueError("missing restart")
        if state.turns.get(key, turn) != turn:
            raise ValueError("the restart recorded a different turn")
        row = record["agents"].get(key)
        if row is None and key in state.carried:
            carried = state.carried[key]
            if carried.agent["state"] not in {"pausing", "paused"}:
                raise ValueError("a previous restart already decided about the turn")
            change.advance(
                [{"event": "agent_carried", "key": key, "agent": carried.agent}]
            )
        elif row is None or row["state"] == "listed":
            if record["state"] == "recovering":
                if turn.boot_id not in state.ended_boot_ids:
                    raise ValueError("the restart does not own this boot")
            elif not (
                record["state"] == "pausing"
                and row
                and row["before"] == "pause"
                and turn.boot_id == state.boot.boot_id
            ):
                raise ValueError("the restart did not agree to pause this turn")
            change.advance([{"event": "agent_pausing", "key": key}], turns=[turn])
        return _origin(change.state, restart_id, turn)


def _not_stopped(store: RebootStore, restart_id: str, turn: Turn, reason: str) -> None:
    with store.change(restart_id) as change:
        state = change.state
        if (
            state.record
            and state.record["state"] in {"pausing", "canceling"}
            and state.turns.get(turn.turn_dir) == turn
            and state.agent_row(turn.turn_dir).get("state") == "pausing"
        ):
            change.advance(
                [{"event": "agent_pause_failed", "key": turn.turn_dir, "note": reason}]
            )


def _origin(state: RebootState, restart_id: str, turn: Turn) -> str:
    record = state.record
    if (
        not record
        or record["restart_id"] != restart_id
        or state.turns.get(turn.turn_dir) != turn
    ):
        raise ValueError("the restart or turn changed")
    row = record["agents"][turn.turn_dir]
    if row["state"] in {"paused", "pending", "held"} and row.get("hold"):
        return str(row["hold"]["restart_id"])
    if row["state"] != "pausing" or not row.get("pause_restart_id"):
        raise ValueError("the restart no longer needs this pause")
    return str(row["pause_restart_id"])


def _publish(
    store: RebootStore,
    restart_id: str,
    turn: Turn,
    state: RebootState,
    record: _Json,
    result: _Json | None,
    accept_unsaved: _Json | None = None,
) -> _PauseResult:
    """Recheck custody at the same revision, then publish in ledger-first order."""
    hijack_id = record["hijack_id"]
    facts = pause_facts(state, turn, hijack_id)
    if facts["liveness"] != "dead" or facts["pause"] != "not_paused":
        raise ValueError("the writer is still active or another hijack has custody")
    with (
        acquire_hijack_lock("record", ledger.hijack_record_lock_path(hijack_id)),
        patch_lock(turn.project_file),
    ):
        current = ledger.read_hijack_record_payload(
            ledger.hijack_record_path(hijack_id)
        )
        if not current or current != record:
            raise ValueError("the hijack changed during readback")
        pinned = check_paused_member(turn, current)
        if result is not None:
            current = ledger.cas_advance_record_locked(
                current, {"event": "record_save", "save_result": result}
            )
        if current["state"] == "stopping":
            current = ledger.cas_advance_record_locked(
                current, {"event": "confirmed_stop"}
            )
        if current["state"] != "held":
            raise ValueError("the hijack no longer holds the workspace")
        save = current["save_result"]
        observation = verified_hold_observation(turn, facts, current, pinned)
        with store.change(restart_id) as change:
            if _origin(change.state, restart_id, turn) != current["restart_id"]:
                raise ValueError("the pause changed during readback")
            restart = change.state.record
            assert restart is not None
            decision = judge_restart_hold(restart, observation)
            hold = (decision.get("verdict") or {}).get("hold")
            if not hold:
                raise ValueError(decision["text"])
            row = restart["agents"][turn.turn_dir]
            if row.get("hold") and row["hold"] != hold:
                raise ValueError("the planned pause has changed")
            if accept_unsaved is not None and restart["state"] != "pausing":
                raise ValueError("the restart changed while awaiting an answer")
            unfinished = row["state"] == "pausing"
            if accept_unsaved is not None or (
                restart["state"] == "canceling"
                and unfinished
                and not hold["work_saved"]
            ):
                change.advance(
                    [
                        {
                            "event": "agent_pause_unsaved",
                            "key": turn.turn_dir,
                            "hold": hold if accept_unsaved is None else accept_unsaved,
                            "observation": observation,
                        }
                    ]
                )
            elif (
                restart["state"] in {"pausing", "canceling"}
                and unfinished
                and hold["work_saved"]
            ):
                change.advance(
                    [{"event": "agent_paused", "key": turn.turn_dir, "hold": hold}]
                )
        return _PauseResult(
            True,
            hold["work_saved"],
            save.get("reason") or "verified",
            hijack_id,
            current["revision"],
            hold,
        )


__all__ = ["pause_turn", "recheck_pause_save"]
