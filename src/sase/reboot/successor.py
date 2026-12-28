"""Continue one paused working turn through ordinary keep-work admission.

The restart persists consent and the attempt ID first. A short-lived, per-hold
file lock fences the gap before the hijack CAS. A free lock and an unchanged
held revision prove that no resolver for that attempt can still begin. Once
the CAS wins, only hijack admission and its reconciliation own the successor.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from sase.agent.hijack import ledger
from sase.agent.hijack._recover_reconcile_observation import (
    admission_proves_not_dispatched,
)
from sase.agent.hijack.core import agent_hijack_provenance
from sase.agent.hijack.locks import acquire_hijack_lock
from sase.agent.hijack.recover import (
    RecoveryDeps,
    new_launch_identity,
    predecessor_concrete_target,
    recover_hijacked_agent,
)
from sase.agent.hijack.recover_reconcile import reconcile_recovery
from sase.agent.hijack.recover_common import admission_request_id_for
from sase.agent.hijack.recovery_admission import observe_recovery_admission
from sase.core.machine_restart_facade import judge_after_restart, judge_restart_hold
from sase.notification_gates.durability import file_lock
from sase.notification_gates.models import GateError
from sase.reboot._pause_stop import hold_observation
from sase.reboot.errors import RebootStateMoved, RebootStoreError
from sase.reboot.readiness import Readiness
from sase.reboot.returns import Fate, ReturnResult, is_starting, save_fate, standing_of
from sase.reboot.state import RebootState, Turn
from sase.reboot.store import RebootStore

_log = logging.getLogger(__name__)

type _Json = dict[str, Any]
_RETURN_STATES = {"recovering", "canceling", "settled", "canceled"}


def check_reboot_dispatch(hijack: Mapping[str, Any]) -> None:
    """Recheck local custody and cancellation even in a detached coordinator."""
    from sase.core.process_identity import current_boot_id

    state = RebootStore().read()
    key = hijack["artifacts_dir"]
    if state is None or not state.record or key not in state.turns:
        raise ValueError("the restart no longer knows this paused turn")
    if state.boot.boot_id != current_boot_id():
        raise ValueError("the new boot has not been observed yet")
    row = state.agent_row(key)
    hold = row.get("hold") or {}
    if (
        hold.get("hijack_id") != hijack["hijack_id"]
        or hold.get("restart_id") != hijack["restart_id"]
        or row["state"] not in {"held", "paused", "pending", "starting", "needs_you"}
    ):
        raise ValueError("the restart no longer owns this hold")
    observation = hold_observation(state, state.turns[key], dict(hijack))
    agent = observation["agent"]
    # The coordinator can outlive the job that admitted it. A personal
    # recovery from the panel is itself explicit, but cannot undo a stop.
    own = row.get("launch_id") == hijack["launch_identity"]
    if own and (not is_starting(row, "continue") or key in state.carried):
        raise ValueError("this continuation is no longer authorized to dispatch")
    agent.update(
        turn_phase=hijack["interrupted_turn"]["turn_phase"],
        finalizer_phase=hijack["interrupted_turn"].get("finalizer_phase"),
        work_saved=hold["work_saved"],
        continue_agreed=row["continue_agreed"],
    )
    (answer,) = judge_after_restart(
        [agent],
        current_boot_id=state.boot.boot_id,
        ended_boot_ids=state.ended_boot_ids,
        repeated=state.record["repeated"],
        recovery_off=observation["recovery_off"],
        # The starting event durably bound this decision to the attempt.
        # A carried attempt loses its automatic decision on the next boot.
        continue_after_unplanned=own and row.get("after") == "continue",
    )
    if answer["how"] != "continue" or (
        own and not row["resume_requested"] and answer["verdict"] != "continue"
    ):
        raise ValueError(answer["text"])


def continue_turn(
    store: RebootStore,
    turn_dir: str,
    *,
    resume: Mapping[str, Any] | None = None,
    readiness: Readiness | None = None,
    seconds: float = 15.0,
    continue_after_unplanned: bool = False,
    deps: RecoveryDeps | None = None,
) -> ReturnResult:
    """Try one continuation. Pass the exact displayed hold for explicit resume.

    A caller without *resume* can only act on existing consent. A deferred
    request survives the CLI process. The deadline bounds the wait for the
    bootstrap acknowledgement, leaving later passes to reconcile late arrivals.
    """
    deadline = time.monotonic() + max(0.0, seconds)
    state = store.read()
    row = state.agent_row(turn_dir) if state else {}
    hold = row.get("hold")
    if not state or not hold or (resume is not None and hold != resume):
        return ReturnResult(turn_dir, "left", "no matching reboot hold")
    try:
        with file_lock(_lock_path(hold), timeout=0):
            state = _adopt(store, state, turn_dir)
            row = state.agent_row(turn_dir)
            if row.get("hold") != hold:
                raise RebootStateMoved("the pause changed")
            if result := _settle(store, state, turn_dir):
                return result
            if resume is not None and row["state"] == "held":
                want = _judge(
                    store, state, turn_dir, continue_after_unplanned, resume=True
                )
                if isinstance(want, ReturnResult):
                    return want
                state = want
            if state.agent_row(turn_dir)["state"] not in {"pending", "paused"}:
                return ReturnResult(
                    turn_dir, standing_of(row), "no continuation is due"
                )
            judged = _judge(store, state, turn_dir, continue_after_unplanned)
            if isinstance(judged, ReturnResult):
                return judged
            state = judged
            turn = state.turns[turn_dir]
            record = ledger.load_record(hold["hijack_id"])
            try:
                blocker = _blocker(turn, record, readiness or Readiness())
            except Exception as error:
                blocker = str(error) or "could not check readiness"
            if blocker:
                return _defer(store, state, turn_dir, blocker)
            # Network checks and the bead refresh may have taken time.
            launch_id = new_launch_identity()
            started = _judge(
                store, state, turn_dir, continue_after_unplanned, launch_id=launch_id
            )
            if isinstance(started, ReturnResult):
                return started
            attempt = started.agent_row(turn_dir)["hold"]
            seams = deps or RecoveryDeps()
            try:
                recovery = recover_hijacked_agent(
                    attempt["hijack_id"],
                    action="continue",
                    expected_hijack_id=attempt["hijack_id"],
                    expected_revision=attempt["revision"],
                    deps=replace(
                        seams,
                        launch_identity=launch_id,
                        settle_timeout_seconds=min(
                            seams.settle_timeout_seconds,
                            max(0.0, deadline - time.monotonic()),
                        ),
                    ),
                )
                note = recovery.message or ""
            except Exception as error:
                _log.warning("Continuation interrupted for %s", turn_dir, exc_info=True)
                note = str(error) or "continuation interrupted"
            return _settle(store, started, turn_dir, note=note) or ReturnResult(
                turn_dir, "starting", note
            )
    except (RebootStateMoved, GateError) as error:
        current = store.read()
        row = current.agent_row(turn_dir) if current else {}
        return ReturnResult(turn_dir, standing_of(row), str(error))


def _blocker(turn: Turn, record: _Json | None, readiness: Readiness) -> str | None:
    if not record or record.get("state") != "held":
        return "the hold has changed"
    workspace = record.get("workspace_dir")
    if not workspace or not Path(workspace).is_dir():
        return "the held workspace is unavailable"
    target = predecessor_concrete_target(record)
    if not target or "/" not in target:
        return "the predecessor's concrete model is unknown"
    project = Path(turn.project_file).parent.name
    return (
        readiness.of_git(workspace)
        or readiness.of_provider(target.split("/", 1)[0])
        or (readiness.of_beads(project) if turn.bead_id else None)
    )


def _judge(
    store: RebootStore,
    state: RebootState,
    key: str,
    opt_in: bool,
    *,
    resume: bool = False,
    launch_id: str | None = None,
) -> RebootState | ReturnResult:
    """Persist one consent, verdict or launch against the exact observed row."""
    assert state.record
    turn = state.turns[key]
    row = state.agent_row(key)
    hijack_id = row["hold"]["hijack_id"]
    with acquire_hijack_lock("record", ledger.hijack_record_lock_path(hijack_id)):
        record = ledger.load_record(hijack_id)
        if not record or record["state"] != "held":
            return ReturnResult(key, "left", "this turn is no longer held")
        try:
            observation = hold_observation(
                state, turn, record, continue_after_unplanned=opt_in
            )
        except (OSError, ValueError) as error:
            return _defer(store, state, key, str(error))
        if observation["agent"]["bead_canceled"] is None:
            if not resume and not launch_id:
                # A stale local store is exactly what the readiness refresh
                # can fix. Only the second observation can authorize a launch.
                return state
            return _defer(store, state, key, "could not check bead cancellation")
        with store.change(state.record["restart_id"]) as change:
            current = change.state.record
            if (
                not current
                or change.state.agent_row(key) != row
                or change.state.turns[key] != turn
            ):
                raise RebootStateMoved("the paused turn changed")
            decision = judge_restart_hold(current, observation)
            verdict = decision["verdict"]
            if resume:
                if not decision["eligible"]:
                    return ReturnResult(key, "left", decision["text"])
                change.advance(
                    [{"event": "agent_resumed", "key": key, "observation": observation}]
                )
            elif not verdict:
                return ReturnResult(key, "left", decision["text"])
            else:
                events = [{"event": "agent_decided", "verdict": verdict}]
                if verdict["verdict"] == "continue" and launch_id:
                    events.append(
                        {
                            "event": "agent_starting",
                            "key": key,
                            "launch_id": launch_id,
                            "hold": verdict["hold"],
                        }
                    )
                change.advance(events)
                if verdict["verdict"] != "continue":
                    return ReturnResult(key, "left", verdict["text"])
    return change.state


def _defer(
    store: RebootStore, state: RebootState, key: str, reason: str
) -> ReturnResult:
    assert state.record
    with store.change(state.record["restart_id"]) as change:
        row = change.state.agent_row(key)
        if row == state.agent_row(key) and row.get("state") in {"paused", "pending"}:
            change.advance([{"event": "agent_deferred", "key": key, "note": reason}])
    return ReturnResult(key, "deferred", reason)


def _lock_path(hold: _Json) -> Path:
    return ledger.hijack_record_path(hold["hijack_id"]).with_suffix(".continue.lock")


def _adopt(store: RebootStore, state: RebootState, key: str) -> RebootState:
    if not state.record or state.record["state"] not in _RETURN_STATES:
        raise RebootStateMoved("the restart is not returning agents yet")
    with store.change(state.record["restart_id"]) as change:
        if key not in (change.state.record or {})["agents"]:
            carried = change.state.carried.get(key)
            if not carried or carried != state.carried.get(key):
                raise RebootStateMoved("the carried turn changed")
            change.advance(
                [{"event": "agent_carried", "key": key, "agent": carried.agent}]
            )
    return change.state


def settle_continuations(store: RebootStore, state: RebootState) -> list[ReturnResult]:
    """Offline pass. Adopt carried rows and repair independently settled holds too."""
    if not state.record or state.record["state"] not in _RETURN_STATES:
        return []
    results = []
    for key in dict.fromkeys((*state.record["agents"], *state.carried)):
        row = state.agent_row(key)
        hold = row.get("hold")
        if not hold or row["state"] in {"back", "left_alone"}:
            continue
        try:
            with file_lock(_lock_path(hold), timeout=0):
                current = _adopt(store, state, key) if key in state.carried else state
                if current.agent_row(key).get("hold") != hold:
                    continue
                if result := _settle(store, current, key):
                    results.append(result)
        except (GateError, RebootStateMoved):
            continue
        except RebootStoreError:
            raise
        except Exception:
            _log.warning("Cannot settle continuation for %s", key, exc_info=True)
    return results


def _settle(
    store: RebootStore, state: RebootState, key: str, *, note: str = ""
) -> ReturnResult | None:
    """Only the ledger and admission evidence can prove a launch or a rollback."""
    assert state.record
    row = state.agent_row(key)
    hold = row["hold"]
    hijack_id = hold["hijack_id"]
    record = ledger.load_record(hijack_id)
    starting = is_starting(row, "continue")
    if row["state"] in {"back", "left_alone"}:
        return ReturnResult(key, standing_of(row))
    if not record or (
        record.get("hijack_id") != hijack_id
        or record.get("artifacts_dir") != key
        or record.get("project_file") != hold["project_file"]
        or agent_hijack_provenance(record)["restart_id"] != hold["restart_id"]
        or record.get("revision", 0) < hold["revision"]
    ):
        if starting:
            return save_fate(
                store,
                state,
                key,
                row["launch_id"],
                Fate("unclear", "cannot verify the hijack ledger"),
            )
        return ReturnResult(key, "left", "cannot verify the hijack ledger")
    if record["state"] in {"resolving", "resolved"} and record.get("launch_identity"):
        repair = reconcile_recovery(record)
        record = ledger.load_record(hijack_id) or record
        if record["state"] == "resolving":
            message = note or repair.get("message") or "waiting for takeover"
            if starting and repair.get("outcome") == "retain_with_error":
                return save_fate(
                    store, state, key, row["launch_id"], Fate("unclear", message)
                )
            return ReturnResult(
                key, "left" if row["state"] == "needs_you" else "starting", message
            )
    if record["state"] in {"resolved", "dismissed", "expired"}:
        try:
            with store.change(state.record["restart_id"]) as change:
                if change.state.agent_row(key) != row:
                    raise RebootStateMoved("another process settled the hold")
                change.advance(
                    [{"event": "agent_hold_ended", "key": key, "hijack": record}]
                )
        except ValueError as error:
            if starting:
                return save_fate(
                    store, state, key, row["launch_id"], Fate("unclear", str(error))
                )
            return ReturnResult(key, "left", str(error))
        settled = change.state.agent_row(key)
        return ReturnResult(key, standing_of(settled), settled["text"])
    if record["state"] == "resolving":
        return ReturnResult(key, "starting", "another recovery is in progress")
    if not starting:
        return None
    launch_id = row["launch_id"]
    if record["state"] == "held":
        failed = record.get("failed_launch_identity") == launch_id
        if record["revision"] == hold["revision"] or failed:
            try:
                admission = observe_recovery_admission(
                    admission_request_id_for(hijack_id, launch_id)
                )
            except Exception:
                admission = None
            if not admission_proves_not_dispatched(admission):
                return save_fate(
                    store,
                    state,
                    key,
                    launch_id,
                    Fate("unclear", "cannot rule out dispatch of this request"),
                )
            reason = note or record.get("error") or "the resolver did not start"
            return save_fate(
                store,
                state,
                key,
                launch_id,
                Fate("never", reason),
                failed_hijack=record if failed else None,
            )
    return save_fate(
        store, state, key, launch_id, Fate("unclear", "the hold changed during launch")
    )
