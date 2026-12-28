"""Take the exact working member into hijack custody, including after a crash.

The restart has already recorded agent_pausing. The target slot serializes
reservation with personal hijacks and the finish boundary. The durable intent
then keeps the runner from beginning to finish or staging a new handoff.
"""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from sase.ace.patch import patch_lock
from sase.agent._staged_handoff_store import (
    STAGED_HANDOFF_FILENAME,
    STAGING_RESERVATION_FILENAME,
    acquire_handoff_locks,
)
from sase.agent._user_kill_intent import user_kill_intent_path
from sase.agent.hijack import ledger
from sase.agent.hijack._stop_claim import (
    ensure_hijacked_settlement,
    pin_claim,
    remove_intent,
    unpin_claim,
)
from sase.agent.hijack._stop_models import HijackTarget, StopDeps
from sase.agent.hijack._stop_orchestrator_common import (
    build_stop_blocked_result,
    terminate_with_retry,
)
from sase.agent.hijack._stop_orchestrator_transaction import (
    requested_stop_record,
    write_stop_intent,
)
from sase.agent.hijack._stop_target import member_target
from sase.agent.hijack.core import agent_hijack_provenance, agent_hijack_reboot_pause
from sase.agent.runner_start_read import read_runner_start
from sase.core.machine_restart_facade import judge_before_restart
from sase.reboot.facts import pause_facts, read_claims, turn_of_process
from sase.reboot.records import TurnRecords, read_record, read_turn_records
from sase.reboot.state import RebootState, Turn
from sase.running_field import WorkspaceClaim
from sase.turns.finish_boundary import finish_boundary

type _Json = dict[str, Any]


def _pause_claim(turn: Turn, *, pinned: bool, retry: bool = False) -> WorkspaceClaim:
    """Require one launch on this slot, with only our pin allowed to differ."""
    before = WorkspaceClaim.from_line(turn.claim or "")
    if (
        before is None
        or before.workspace_num <= 0
        or before.pid != turn.pid
        or before.artifacts_timestamp != Path(turn.artifacts_dir).name
    ):
        raise ValueError("missing or invalid numbered launch claim")
    rows = [
        row
        for row in read_claims(turn.project_file)
        if row.workspace_num == before.workspace_num
        or row.artifacts_timestamp == before.artifacts_timestamp
    ]
    allowed = (
        {replace(before, pinned=True).to_line().strip()} if pinned or retry else set()
    )
    if not pinned:
        allowed.add(turn.claim or "")
    if len(rows) != 1 or rows[0].to_line().strip() not in allowed:
        raise ValueError("the workspace claim changed")
    return rows[0]


def _read_member(turn: Turn) -> tuple[TurnRecords, TurnRecords, Turn]:
    running = read_turn_records(turn.turn_dir)
    launched = (
        running
        if turn.turn_dir == turn.artifacts_dir
        else read_turn_records(turn.artifacts_dir)
    )
    observed = turn_of_process([launched, running])
    if (
        not running.text("name")
        or running.is_command
        or running.has_other_owner
        or not running.is_same_process(launched)
        or not turn.pid
        or turn.pid <= 1
        or observed != replace(turn, claim=None)
    ):
        raise ValueError("the working turn, launch or process identity changed")
    return launched, running, observed


def _member(turn: Turn, *, retry: bool) -> tuple[HijackTarget, Turn]:
    launched, running, observed = _read_member(turn)
    name = running.text("name")
    assert name is not None
    claim = _pause_claim(turn, pinned=False, retry=retry)
    meta = dict(running.meta or {})
    if any(
        (member.meta or {}).get("workspace_num", claim.workspace_num)
        != claim.workspace_num
        for member in (launched, running)
    ):
        raise ValueError("the turn names another workspace")
    start = read_runner_start(turn.artifacts_dir).start
    workspace = launched.text("workspace_dir", "workspace_root")
    if not workspace and start and start.workspace_num == claim.workspace_num:
        workspace = start.workspace_dir
    target = member_target(
        name,
        artifacts_dir=turn.turn_dir,
        project_name=Path(turn.project_file).parent.name,
        project_file=turn.project_file,
        timestamp=Path(turn.artifacts_dir).name,
        is_home=False,
        status="RUNNING",  # Historical member, never probe an ended boot's PID.
        meta=meta,
        claim=claim,
        launch_workspace=workspace,
    )
    if target.is_monitor_turn or target.is_gate_turn or target.monitor_id:
        raise ValueError("the turn belongs to a gate or monitor")
    # _pause_claim compared the complete row, allowing only our added pin.
    observed = replace(observed, claim=turn.claim)
    return target, observed


def _check_marker(turn: Turn, record: _Json, *, required: bool) -> bool:
    directory = Path(turn.turn_dir)
    done = read_record(directory / "done.json")
    if not done and not required and not (directory / "done.json").exists():
        return False
    recovery = done.get("recovery")
    if (
        done.get("outcome") != "hijacked"
        or not isinstance(recovery, dict)
        or recovery.get("kind") != "hijack"
        or recovery.get("state") != "pending"
        or recovery.get("hijack_id") != record["hijack_id"]
        or (
            (required or "origin" in recovery or "restart_id" in recovery)
            and agent_hijack_provenance(recovery)["restart_id"] != record["restart_id"]
        )
        or done.get("project_file", turn.project_file) != turn.project_file
        or done.get("workspace_num", record["workspace_num"]) != record["workspace_num"]
    ):
        raise ValueError("the turn has no matching hijack marker")
    return True


def check_paused_member(
    turn: Turn, record: _Json, *, allow_promotion: bool = False
) -> str:
    """Recheck the owner, marker and pin even after a lengthy readback."""
    _, running, _ = _read_member(turn)
    same_member = running.text("name") == record["agent_name"] and running.text(
        "agent_session"
    ) == record.get("session")
    if allow_promotion and not same_member and not record.get("session"):
        # Keep-work recovery promotes a bare predecessor before reserving
        # the child. The rename can survive a crash before the reservation.
        from sase.agent._agent_session_promotion import (
            is_exact_agent_session_root_promotion,
        )
        from sase.core.agent_identity_facade import normalize_owned_agent_name

        same_member = is_exact_agent_session_root_promotion(
            running.text("name"),
            normalize_owned_agent_name(record["agent_name"]),
            running.meta or {},
        )
    if (
        not same_member
        or (running.meta or {}).get("workspace_num", record["workspace_num"])
        != record["workspace_num"]
    ):
        raise ValueError("the paused session member changed")
    _check_marker(turn, record, required=True)
    return _pause_claim(turn, pinned=True).to_line().strip()


def hold_observation(
    state: RebootState,
    turn: Turn,
    hijack: _Json,
    *,
    continue_after_unplanned: bool = False,
    preview: bool = False,
) -> _Json:
    """Read the exact hold for the core's decision, without repairing or launching.

    A matching pending marker is the result of the pause itself. Never hide
    a real result, a changed process, or a competing stop behind that marker.
    """
    from sase.config import get_reboot_recover_agents

    facts = pause_facts(state, turn, hijack["hijack_id"])
    if facts["pause"] != "not_paused":
        raise ValueError("cannot rule out another hijack of this turn")
    # A status read must not create a lock file or wait on an editor. Its
    # snapshot never authorizes a launch. Admission rereads under the lock.
    with nullcontext() if preview else patch_lock(turn.project_file):
        pinned = check_paused_member(turn, hijack, allow_promotion=True)
    return {
        **verified_hold_observation(turn, facts, hijack, pinned),
        "recovery_off": not get_reboot_recover_agents(),
        "continue_after_unplanned": continue_after_unplanned,
    }


def verified_hold_observation(
    turn: Turn, facts: _Json, hijack: _Json, pinned: str
) -> _Json:
    """Only a verified pending marker is evidence of the pause itself."""
    return {
        "turn": asdict(turn),
        "agent": {**facts, "pause": "restart", "finished": False},
        "hijack": hijack,
        "pinned_claim": pinned,
    }


def _finished_first(target: HijackTarget, record: _Json) -> None:
    done = read_record(Path(target.artifacts_dir) / "done.json")
    if not done.get("outcome") or done["outcome"] == "hijacked":
        return
    if record["state"] in ("requested", "stopping"):
        intent = read_record(user_kill_intent_path(target.artifacts_dir))
        if intent.get("hijack_id") == record["hijack_id"]:
            if not record["prior_pin_state"]:
                unpin_claim(target)
            remove_intent(target.artifacts_dir)
        ledger.cas_advance_record(record, {"event": "finished_first"})
    raise ValueError("the turn finished first")


def _interrupted(turn: Turn, facts: _Json) -> _Json:
    return {
        "artifacts_dir": turn.artifacts_dir,
        "turn_dir": turn.turn_dir,
        "pid": turn.pid,
        "process_identity": turn.process_identity,
        "claim": turn.claim,
        "turn_phase": facts["turn_phase"],
        "finalizer_phase": facts["finalizer_phase"],
    }


def _adapter(
    state: RebootState,
    turn: Turn,
    observed: Turn,
    restart_id: str,
    facts: _Json,
    record: _Json | None,
) -> str:
    """Only a live planned stop can use the signalling adapter."""
    has_handoff = any(
        Path(directory, filename).exists()
        for directory in {turn.turn_dir, turn.artifacts_dir}
        for filename in (STAGED_HANDOFF_FILENAME, STAGING_RESERVATION_FILENAME)
    )
    if has_handoff:
        raise ValueError("a handoff owns the turn")
    if (
        facts["pause"] != "not_paused"
        or facts["stop_requested"] is not False
        or facts["bead_canceled"] is not False
    ):
        raise ValueError("another stop, hijack or bead cancellation may own the turn")
    if turn.boot_id == state.boot.boot_id:
        adapter = "llm"
        # A runner can observe the intent and settle itself even before we
        # record begin_stop. Without a matching marker only a stop that
        # reached begin_stop could have sent the signal.
        if not (record and facts["liveness"] == "dead"):
            (verdict,) = judge_before_restart([facts])
            if verdict["verdict"] != "pause":
                raise ValueError(verdict["text"])
    else:
        if record:
            # The only result accepted above is this pause's own marker.
            facts.update(
                finished=False,
                turn_phase=record["interrupted_turn"]["turn_phase"],
                finalizer_phase=record["interrupted_turn"].get("finalizer_phase"),
            )
        decision = agent_hijack_reboot_pause(
            {
                "turn": asdict(turn),
                "observed": asdict(observed),
                "restart_id": restart_id,
                "current_boot_id": state.boot.boot_id,
                "ended_boot_ids": list(state.ended_boot_ids),
                "agent": facts,
                # The host finalizes in the runner process itself.
                "finalizer_alive": facts["liveness"] != "dead",
                "has_staged_handoff": has_handoff,
            }
        )
        if not decision["eligible"] or decision["adapter"] != "processless":
            raise ValueError(decision["message"])
        adapter = decision["adapter"]

    return str(adapter)


def _withdraw_unstarted(turn: Turn, restart_id: str, hijack_id: str) -> None:
    """Take back a reservation that never became a stop. Same locks as `_reserve`.

    The intent comes before every other effect on the turn. Without ours, this
    pause did not reach the agent, or somebody else's stop replaced it.
    """
    record = ledger.load_record(hijack_id)
    if record is None or record["state"] != "requested":
        return
    intent = read_record(user_kill_intent_path(turn.turn_dir))
    if intent.get("hijack_id") == hijack_id:
        return
    if (
        record["artifacts_dir"] != turn.turn_dir
        or agent_hijack_provenance(record)["restart_id"] != restart_id
    ):
        raise ValueError("the saved hijack no longer matches this turn")
    if intent and intent.get("mode") != "hijack" and not record["prior_pin_state"]:
        try:
            target, _ = _member(turn, retry=True)
        except ValueError:
            # The claim is not ours to change any more.
            pass
        else:
            unpin_claim(target)
    ledger.withdraw_requested_locked(record)
    raise ValueError("the restart was canceled before the stop began")


def _reserve(
    state: RebootState,
    turn: Turn,
    restart_id: str,
    hijack_id: str,
) -> tuple[HijackTarget, _Json]:
    """Called under the handoff and finish locks. Never wait for a process here."""
    record = ledger.load_record(hijack_id)
    target, observed = _member(turn, retry=record is not None)
    key = ledger.target_key_for(turn.project_file, target.agent_session or target.name)
    if ledger.target_is_reserved(key, except_id=hijack_id):
        raise ValueError("another hijack owns this session")
    facts = pause_facts(state, turn, hijack_id)
    saved = _interrupted(turn, facts)
    settled = False
    if record is not None:
        original = record.get("interrupted_turn") or {}
        if (
            agent_hijack_provenance(record)["restart_id"] != restart_id
            or record["target_key"] != key
            or record["artifacts_dir"] != target.artifacts_dir
            or record["project_file"] != target.project_file
            or record["agent_name"] != target.name
            or record.get("session") != target.agent_session
            or record["workspace_num"] != target.workspace_num
            or record["workspace_dir"] != target.workspace_dir
            or record["expected_claim_owner_pid"] != turn.pid
            or any(
                original.get(k) != v
                for k, v in saved.items()
                if not k.endswith("_phase")
            )
            or record["state"] not in {"requested", "stopping", "stop_blocked", "held"}
        ):
            raise ValueError("the saved hijack no longer matches this turn")
        settled = _check_marker(turn, record, required=False)
        if record["state"] == "held":
            check_paused_member(turn, record)
            return target, record

    intent = read_record(user_kill_intent_path(turn.turn_dir))
    if state.record and state.record["state"] == "canceling" and not record:
        # The process may have died between the reservation and the record.
        ledger.release_target_slot_locked(key, hijack_id)
        raise ValueError("the restart was canceled before the stop began")
    if intent and (
        record is None
        or intent.get("mode") != "hijack"
        or intent.get("hijack_id") != hijack_id
        or agent_hijack_provenance(intent)["restart_id"] != restart_id
    ):
        raise ValueError("another stop owns the turn")
    # Until it has begun stopping, the reservation alone is no evidence
    # that this pause interrupted the runner.
    interrupted = (
        record if record and (record["state"] != "requested" or settled) else None
    )
    adapter = _adapter(state, turn, observed, restart_id, facts, interrupted)
    if record is None:
        if ledger.claim_target_slot_locked(key, hijack_id) != hijack_id:
            raise ValueError("another hijack won the target slot")
        record = ledger.create_record(
            requested_stop_record(
                target,
                target_key=key,
                resolved_id=hijack_id,
                adapter=adapter,
                restart_id=restart_id,
                interrupted_turn=saved,
            )
        )
    if (
        not intent
        and write_stop_intent(
            target,
            record,
            adapter=adapter,
            source="reboot",
            reason="paused for a machine restart",
        )
        is None
    ):
        raise ValueError("cannot persist the pause intent")
    if not pin_claim(target):
        raise ValueError("cannot pin the workspace claim")
    _pause_claim(turn, pinned=True)
    if record["state"] == "requested":
        record = ledger.cas_advance_record(record, {"event": "begin_stop"})
    elif record["state"] == "stop_blocked":
        record = ledger.cas_advance_record(record, {"event": "retry_stop"})
    return target, record


def stop_for_pause(
    state: RebootState,
    turn: Turn,
    restart_id: str,
    hijack_id: str,
) -> tuple[HijackTarget, _Json]:
    """Resume an unfinished stop. Only this boot's verified writer may be signalled."""
    from sase.axe.run_agent_wait_markers import cancel_waiting_marker_for_hijack

    if not Path(turn.turn_dir).is_dir():
        raise ValueError("the turn directory is missing")
    try:
        with acquire_handoff_locks(Path(turn.turn_dir)), finish_boundary():
            if state.record and state.record["state"] == "canceling":
                _withdraw_unstarted(turn, restart_id, hijack_id)
            target, record = _reserve(state, turn, restart_id, hijack_id)
    except ValueError:
        existing = ledger.load_record(hijack_id)
        if existing and existing["state"] in {"requested", "stopping"}:
            target, _ = _member(turn, retry=True)
            _finished_first(target, existing)
        raise
    if record["state"] == "held":
        return target, record
    if not cancel_waiting_marker_for_hijack(turn.turn_dir, hijack_id):
        raise ValueError("another hijack canceled the wait")
    _finished_first(target, record)
    _pause_claim(turn, pinned=True)
    intent = read_record(user_kill_intent_path(turn.turn_dir))
    if (
        intent.get("mode") != "hijack"
        or intent.get("hijack_id") != hijack_id
        or agent_hijack_provenance(intent)["restart_id"] != restart_id
    ):
        raise ValueError("the pause intent changed before the stop")
    if turn.boot_id == state.boot.boot_id:
        from sase.agent.user_kill import surviving_agent_processes

        # A reused PID must never select another writer. The terminator
        # independently verifies every process in the tree before signalling.
        target_now, _ = _member(turn, retry=True)
        if (
            target_now.name != target.name
            or target_now.agent_session != target.agent_session
        ):
            raise ValueError("the session member changed before the stop")

        assert turn.pid is not None
        if surviving_agent_processes(turn.pid, artifacts_dir=turn.turn_dir):
            termination = terminate_with_retry(target, deps=StopDeps())
            if not termination.success:
                result = build_stop_blocked_result(
                    target.name,
                    hijack_id,
                    record,
                    termination,
                    subject=target,
                    target=target,
                )
                raise ValueError(result.message)
    _finished_first(target, record)
    if pause_facts(state, turn, hijack_id)["liveness"] != "dead":
        raise ValueError("the writer has not stopped")
    _check_marker(turn, record, required=False)
    ensure_hijacked_settlement(target, hijack_id, pinned_by_us=False)
    _finished_first(target, record)
    check_paused_member(turn, record)
    return target, record
