"""Chop verdicts over the real ledger and real successor artifacts."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from sase.agent.escalation_ledger import (
    boundary_gate_id,
    episode_key_for,
    incident_by_id,
)
from sase.bead.model import Status
from sase.gate_turn.member import create_gate_turn_member
from sase.gate_turn.store import list_gate_turns
from sase.monitor.member import create_monitor_member
from sase.notification_gates.model_turn import GateTurnSpec
from sase.scripts._escalation_chop_common import Counts
from sase.scripts._escalation_chop_reconcile import _reconcile_one
from tests._escalation_helpers import (
    LANE,
    ORIGIN_NAME,
    SUCCESSOR_NAME,
    launch_reserved,
    lineage_meta,
    make_member,
    rebuild_index,
    reserve_incident,
    update_json,
    withheld_questions,
)
from tests._monitor_wait_dependency_helpers import (
    live_receiver_process,
    write_receiver_launch_receipt,
)
from tests._stranded_collector_helpers import epic, phase, wire_collector
from tests.monitor._fixtures import DEAD_PID, record_from_disk, write_project_file

PROJECT = "esc-chain"
INCIDENT = "inc-chain"
LAUNCHED_AT = 1_765_500_000.0
NOW = LAUNCHED_AT + 3_600.0


@pytest.fixture(autouse=True)
def _creator_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SASE_FINALIZER_OWNED_TURN", "SASE_ARTIFACTS_DIR", "SASE_AGENT_NAME"):
        monkeypatch.delenv(name, raising=False)
    write_project_file(PROJECT)


def _launched_question(*, successor_done: dict[str, Any] | None) -> str:
    """Write an origin, its launched incident, and the first successor."""
    origin = make_member(
        PROJECT,
        "20251212000000",
        ORIGIN_NAME,
        done={"outcome": "completed"},
        role_suffix="--0",
        agent_session_role="root",
    )
    reserve_incident(
        INCIDENT,
        {
            "questions_json": withheld_questions(),
            "predecessor_artifacts_dir": origin,
        },
        at=LAUNCHED_AT,
    )
    launch_reserved(INCIDENT, at=LAUNCHED_AT)
    successor = make_member(
        PROJECT,
        "20251212000100",
        SUCCESSOR_NAME,
        done=successor_done,
        role_suffix="--esc",
        escalation_lineage=lineage_meta(INCIDENT),
        run_started_at="2025-12-12T00:01:00+00:00",
    )
    rebuild_index()
    return successor


def _gate_member(*, next_action: str | None = "Carry on.") -> str:
    """Create the successor's own pending gate through the real member writer."""
    turn = GateTurnSpec.from_mapping(
        {
            "pending_status": "GATE",
            "settled_status": "GATED",
            "next": {"prompt": next_action},
        },
        branches=(("go",),),
        allow_branch_subsets=False,
    )
    return create_gate_turn_member(
        PROJECT,
        {
            "name": SUCCESSOR_NAME,
            "agent_session": LANE,
            "model": "opus",
            "escalation_lineage": lineage_meta(INCIDENT),
        },
        lane=LANE,
        suffix="--gate",
        prev_artifacts_timestamp="20251212000100",
        workspace_num=None,
        gate_id="own-gate",
        gate_kind="custom",
        label="Proceed?",
        reason="wait for reviewer",
        creator_agent=SUCCESSOR_NAME,
        timeout_seconds=86_400.0,
        request_fingerprint=None,
        turn=turn,
    )


def _settle_gate(artifacts_dir: str, *, ended_at: float, **fields: object) -> None:
    update_json(
        Path(artifacts_dir) / "agent_meta.json", gate_state="answered", **fields
    )
    update_json(
        Path(artifacts_dir) / "done.json",
        outcome="gated",
        gate_state="answered",
        finished_at=ended_at,
        **fields,
    )
    rebuild_index()


def _reconcile(*, now: float = NOW) -> Counts:
    incident = incident_by_id(INCIDENT)
    assert incident is not None
    counts = Counts()
    _reconcile_one(incident, now=now, counts=counts)
    return counts


def _state() -> tuple[str, str | None]:
    incident = incident_by_id(INCIDENT)
    assert incident is not None
    reason = incident.get("reason")
    return str(incident["state"]), reason if isinstance(reason, str) else None


def _republished() -> list[str]:
    return [
        gate.gate_id
        for gate in list_gate_turns(project=PROJECT)
        if gate.gate_id == boundary_gate_id(INCIDENT)
    ]


@pytest.mark.parametrize("successor_done", [{"outcome": "gated"}, None])
def test_pending_gate_head_keeps_the_incident_launched(
    successor_done: dict[str, Any] | None,
) -> None:
    _launched_question(successor_done=successor_done)
    _gate_member()

    counts = _reconcile()

    assert _state()[0] == "launched"
    assert counts.failed == 0
    assert _republished() == []


MONITOR_NAME = f"{LANE}--mon"
FOLLOWUP_NAME = f"{LANE}--1"
FOLLOWUP_TS = "20991212999999"


def _settle_monitor(
    artifacts_dir: str,
    *,
    ended_at: float,
    followup_agent: str,
    followup_outcome: str = "launched",
) -> None:
    turn = {
        "kind": "monitor",
        "state": "timeout",
        "followup_outcome": followup_outcome,
        "followup_agent": followup_agent,
    }
    update_json(
        Path(artifacts_dir) / "agent_meta.json",
        monitor_state="timeout",
        monitor_followup_outcome=followup_outcome,
        monitor_followup_agent=followup_agent,
        agent_session_turn=turn,
    )
    update_json(
        Path(artifacts_dir) / "done.json",
        outcome="monitored",
        monitor_state="timeout",
        monitor_followup_outcome=followup_outcome,
        monitor_followup_agent=followup_agent,
        finished_at=ended_at,
        agent_session_turn=turn,
    )
    rebuild_index()


def _launched_monitor() -> str:
    origin = make_member(
        PROJECT,
        "20251212000000",
        ORIGIN_NAME,
        done={"outcome": "completed"},
        role_suffix="--0",
        agent_session_role="root",
    )
    reserve_incident(
        INCIDENT,
        {
            "questions_json": withheld_questions(),
            "predecessor_artifacts_dir": origin,
        },
        at=LAUNCHED_AT,
    )
    launch_reserved(INCIDENT, at=LAUNCHED_AT, successor=MONITOR_NAME)
    monitor = create_monitor_member(
        PROJECT,
        {
            "name": MONITOR_NAME,
            "agent_session": LANE,
            "model": "opus",
            "escalation_lineage": lineage_meta(INCIDENT),
        },
        lane=LANE,
        suffix="--mon",
        prev_artifacts_timestamp="20251212000000",
        workspace_num=None,
        monitor_id="mon-1",
        command="just check",
        cwd="/tmp",
        label="check",
        reason="verify",
        next_action="Report.",
        start_status="TESTING",
        stop_status="TESTED",
        timeout_seconds=60.0,
        tail_lines=10,
        next_output="tail",
        request_fingerprint="fp",
    )
    rebuild_index()
    return monitor


def test_running_monitor_head_keeps_the_incident_launched() -> None:
    _launched_question(successor_done={"outcome": "monitored"})
    create_monitor_member(
        PROJECT,
        {
            "name": SUCCESSOR_NAME,
            "agent_session": LANE,
            "model": "opus",
            "escalation_lineage": lineage_meta(INCIDENT),
        },
        lane=LANE,
        suffix="--mon",
        prev_artifacts_timestamp="20251212000100",
        workspace_num=None,
        monitor_id="mon-1",
        command="just check",
        cwd="/tmp",
        label="check",
        reason="verify",
        next_action="Report.",
        start_status="TESTING",
        stop_status="TESTED",
        timeout_seconds=60.0,
        tail_lines=10,
        next_output="tail",
        request_fingerprint="fp",
    )

    counts = _reconcile()

    assert _state()[0] == "launched"
    assert counts.failed == 0


def test_live_monitor_followup_receipt_keeps_the_incident_launched() -> None:
    monitor = _launched_monitor()
    _settle_monitor(
        monitor,
        ended_at=NOW - 300,
        followup_agent=FOLLOWUP_NAME,
    )
    pid, token = live_receiver_process()
    write_receiver_launch_receipt(
        Path(monitor),
        identity=FOLLOWUP_NAME,
        pid=pid,
        process_identity=token,
    )

    counts = _reconcile()

    assert _state()[0] == "launched"
    assert counts.failed == 0
    assert counts.deferred == 0
    assert counts.reconciled == 0


def test_settled_monitor_without_a_live_receipt_uses_normal_reconciliation() -> None:
    monitor = _launched_monitor()
    _settle_monitor(
        monitor,
        ended_at=NOW - 300,
        followup_agent=FOLLOWUP_NAME,
    )

    counts = _reconcile()

    assert _state()[0] == "resolved"
    assert counts.reconciled == 1
    assert counts.failed == 0


def test_receipt_published_successor_defers_when_lookup_misses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monitor = _launched_monitor()
    _settle_monitor(
        monitor,
        ended_at=NOW - 300,
        followup_agent=FOLLOWUP_NAME,
    )
    receiver = make_member(
        PROJECT,
        FOLLOWUP_TS,
        FOLLOWUP_NAME,
        done={"outcome": "completed"},
        role_suffix="--1",
        escalation_lineage=lineage_meta(INCIDENT),
    )
    write_receiver_launch_receipt(
        Path(monitor),
        identity=FOLLOWUP_NAME,
        pid=DEAD_PID,
        process_identity="boot:1",
        receiver_artifacts_dir=receiver,
    )
    rebuild_index()
    monkeypatch.setattr(
        "sase.scripts._escalation_chop_reconcile.resolve_chain_head",
        lambda _incident, successor: successor,
    )

    counts = _reconcile()

    assert counts.deferred == 1
    assert _state()[0] == "launched"
    assert counts.failed == 0


def test_named_failed_successor_still_fails_the_incident() -> None:
    monitor = _launched_monitor()
    _settle_monitor(
        monitor,
        ended_at=NOW - 300,
        followup_agent=FOLLOWUP_NAME,
    )
    make_member(
        PROJECT,
        FOLLOWUP_TS,
        FOLLOWUP_NAME,
        done={"outcome": "failed"},
        role_suffix="--1",
        escalation_lineage=lineage_meta(INCIDENT),
    )
    write_receiver_launch_receipt(
        Path(monitor),
        identity=FOLLOWUP_NAME,
        pid=DEAD_PID,
        process_identity="boot:1",
    )
    rebuild_index()

    counts = _reconcile()

    assert _state()[0] == "failed"
    assert counts.failed == 1


def test_settled_gate_waits_for_its_pending_followup_then_fails() -> None:
    _launched_question(successor_done={"outcome": "gated"})
    gate = _gate_member()
    _settle_gate(gate, ended_at=NOW - 30)

    counts = _reconcile()
    assert _state()[0] == "launched"
    assert counts.deferred == 1

    counts = _reconcile(now=NOW + 300)
    assert _state() == ("failed", "gate follow-up never launched")
    assert counts.failed == 1
    assert _republished() == [boundary_gate_id(INCIDENT)]


def test_settled_gate_with_failed_followup_fails_immediately() -> None:
    _launched_question(successor_done={"outcome": "gated"})
    gate = _gate_member()
    _settle_gate(gate, ended_at=NOW - 1, gate_followup_outcome="not-launchable")

    counts = _reconcile()

    assert _state() == ("failed", "gate follow-up failed")
    assert counts.failed == 1
    assert _republished() == [boundary_gate_id(INCIDENT)]


def test_failed_followup_with_a_live_retry_still_defers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _launched_question(successor_done={"outcome": "gated"})
    gate = _gate_member()
    _settle_gate(
        gate,
        ended_at=NOW - 1,
        gate_followup_outcome="failed",
        gate_followup_attempt_live=True,
    )
    monkeypatch.setattr(
        "sase.gate_turn.attempt_liveness._followup_lock_is_held", lambda _dir: True
    )

    assert _reconcile().deferred == 1
    assert _state()[0] == "launched"


@pytest.mark.parametrize("followup_outcome", [None, "launched", "suppressed"])
def test_settled_gate_without_an_owed_followup_resolves(
    followup_outcome: str | None,
) -> None:
    _launched_question(successor_done={"outcome": "gated"})
    owes_nothing = followup_outcome is None
    gate = _gate_member(next_action=None if owes_nothing else "Carry on.")
    fields = {} if owes_nothing else {"gate_followup_outcome": followup_outcome}
    _settle_gate(gate, ended_at=NOW - 1, **fields)

    counts = _reconcile()

    assert _state()[0] == "resolved"
    assert counts.reconciled == 1
    assert _republished() == []


def test_dead_head_without_a_done_marker_is_lost() -> None:
    _launched_question(successor_done=None)

    counts = _reconcile()

    assert _state() == ("failed", "successor lost")
    assert counts.failed == 1
    assert _republished() == [boundary_gate_id(INCIDENT)]


def test_live_successor_and_fresh_dead_successor_both_wait() -> None:
    from sase.core.process_identity import process_identity_token

    successor = _launched_question(successor_done=None)
    meta = Path(successor) / "agent_meta.json"
    live = os.getpid()
    update_json(meta, pid=live, process_identity=process_identity_token(live))
    _reconcile()
    assert _state()[0] == "launched"

    update_json(meta, pid=DEAD_PID, process_identity=None)
    counts = _reconcile(now=LAUNCHED_AT + 60)
    assert counts.deferred == 1
    assert _state()[0] == "launched"


def test_recovering_failed_head_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    _launched_question(successor_done={"outcome": "failed"})
    monkeypatch.setattr(
        "sase.bead._stranded_facts_members.recovery_in_flight", lambda _dir: True
    )

    _reconcile()

    assert _state()[0] == "launched"


def test_unreadable_facts_defer_instead_of_failing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _launched_question(successor_done=None)

    def _unreadable(_record: object) -> dict[str, Any]:
        raise OSError("artifact store offline")

    monkeypatch.setattr("sase.bead._stranded_facts_members.member_facts", _unreadable)

    counts = _reconcile()

    assert _state()[0] == "launched"
    assert counts.deferred == 1
    assert counts.failed == 0


def test_reserved_incident_defers_while_its_staged_pipe_exists() -> None:
    from sase.agent._staged_handoff_store import STAGED_HANDOFF_FILENAME
    from sase.agent.staged_handoff import build_pipe_staged_record

    origin = make_member(
        PROJECT, "20251212000000", ORIGIN_NAME, done={"outcome": "completed"}
    )
    reserve_incident(
        INCIDENT,
        {
            "questions_json": withheld_questions(),
            "predecessor_artifacts_dir": origin,
        },
        at=LAUNCHED_AT,
    )
    rebuild_index()
    record = build_pipe_staged_record(
        payload={
            "prompt": "take over",
            "name_token": "esc",
            "escalation": {"incident_id": INCIDENT},
        },
        dirty_obligations_at_stage=[],
        # A re-staged pipe has its own id; only the payload names the incident.
        staged_id="restaged",
    )
    staged_path = Path(origin) / STAGED_HANDOFF_FILENAME
    update_json(staged_path, **record)

    assert _reconcile().deferred == 1
    assert _state()[0] == "reserved"

    staged_path.unlink()
    _reconcile()
    assert _state() == ("failed", "escalation never adopted")


# --- strand outcomes -------------------------------------------------------

BEAD = "sase-demo.1"


def _launched_strand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, ended_at: float
) -> str:
    reserve_incident(
        INCIDENT,
        {
            "project": PROJECT,
            "bead_id": BEAD,
            "last_turn": ORIGIN_NAME,
            "cause": "kept",
        },
        at=LAUNCHED_AT,
        trigger="strand",
        episode_key=episode_key_for(
            trigger="strand",
            project=PROJECT,
            bead_id=BEAD,
            stranded_since=LAUNCHED_AT - 600,
        ),
    )
    name = f"escalation-{INCIDENT}"
    launch_reserved(INCIDENT, at=LAUNCHED_AT, successor=name)
    artifacts_dir = make_member(
        PROJECT,
        "20251212000100",
        name,
        done={"outcome": "completed", "finished_at": ended_at},
        escalation_lineage=lineage_meta(INCIDENT, trigger="strand"),
    )
    rebuild_index()
    monkeypatch.setattr(
        "sase.bead.store_locator.canonical_beads_dir_for_project",
        lambda _project: tmp_path / "beads",
    )
    return artifacts_dir


def _wire_leaf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    artifacts_dir: str,
    *,
    status: Status = Status.IN_PROGRESS,
    children: tuple[Any, ...] = (),
    records: bool = True,
) -> None:
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase(BEAD, assignee=f"escalation-{INCIDENT}", status=status), *children],
        [record_from_disk(artifacts_dir)] if records else [],
    )


def test_settling_strand_defers_then_forwards_as_stranded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts_dir = _launched_strand(tmp_path, monkeypatch, ended_at=NOW - 5)
    _wire_leaf(tmp_path, monkeypatch, artifacts_dir)

    counts = _reconcile()
    assert _state()[0] == "launched"
    assert (counts.deferred, counts.reconciled, counts.forwarded) == (1, 0, 0)

    counts = _reconcile(now=NOW + 7_200)
    incident = incident_by_id(INCIDENT)
    assert incident is not None
    assert (incident["state"], incident["category"]) == ("forwarded", "stranded")
    assert counts.forwarded == 1


def test_strand_resolves_once_the_leaf_is_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts_dir = _launched_strand(tmp_path, monkeypatch, ended_at=NOW - 5)
    _wire_leaf(tmp_path, monkeypatch, artifacts_dir, status=Status.CLOSED)

    counts = _reconcile()

    assert _state()[0] == "resolved"
    assert counts.reconciled == 1


def test_delegated_and_unrecorded_strands_defer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts_dir = _launched_strand(tmp_path, monkeypatch, ended_at=NOW - 3_000)
    _wire_leaf(
        tmp_path,
        monkeypatch,
        artifacts_dir,
        children=(epic("sase-demo.1.1", parent_id=BEAD),),
    )
    assert _reconcile().deferred == 1

    _wire_leaf(tmp_path, monkeypatch, artifacts_dir, records=False)
    assert _reconcile().deferred == 1
    assert _state()[0] == "launched"


# --- recoveries that stood down ---------------------------------------------


def _stand_down(artifacts_dir: str) -> None:
    update_json(Path(artifacts_dir) / "done.json", strand_stood_down=True)
    rebuild_index()


@pytest.mark.parametrize("status", [Status.CLOSED, Status.IN_PROGRESS])
def test_a_recovery_that_stood_down_resolves_its_incident_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: Status
) -> None:
    """The bead can still be owned, so its state must not hold the incident."""
    recovery = _launched_strand(tmp_path, monkeypatch, ended_at=NOW - 5)
    _stand_down(recovery)
    owner = make_member(PROJECT, "20251212000050", ORIGIN_NAME, pid=os.getpid())
    update_json(Path(owner) / "waiting.json", slot_requested_at="2025-12-12T00:00:50Z")
    _wire_leaf(tmp_path, monkeypatch, owner, status=status)

    assert _reconcile().reconciled == 1
    assert _state()[0] == "resolved"

    again = _reconcile(now=NOW + 7_200)
    assert _state()[0] == "resolved"
    assert (again.reconciled, again.forwarded, again.failed) == (0, 0, 0)


def test_a_failed_incident_stays_failed_after_a_stand_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.escalation_ledger import fail_incident

    recovery = _launched_strand(tmp_path, monkeypatch, ended_at=NOW - 5)
    _stand_down(recovery)
    fail_incident(INCIDENT, "successor disappeared")

    _reconcile()

    assert _state() == ("failed", "successor disappeared")


def test_another_incidents_stand_down_does_not_resolve_this_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recovery = _launched_strand(tmp_path, monkeypatch, ended_at=NOW - 5)
    lineage = {**lineage_meta(INCIDENT, trigger="strand"), "incident_id": "other"}
    update_json(Path(recovery) / "agent_meta.json", escalation_lineage=lineage)
    _stand_down(recovery)
    _wire_leaf(tmp_path, monkeypatch, recovery, records=False)

    assert _reconcile().deferred == 1
    assert _state()[0] == "launched"


def test_a_later_strand_is_judged_by_the_turn_that_ran(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.bead.stranded_facts import collect_stranded_work_input
    from sase.core.stranded_work_facade import reduce_stranded_work

    recovery = _launched_strand(tmp_path, monkeypatch, ended_at=NOW - 3_000)
    _stand_down(recovery)
    worker = make_member(
        PROJECT,
        "20251212000050",
        ORIGIN_NAME,
        done={"outcome": "completed", "finished_at": NOW - 3_500},
    )
    records = [record_from_disk(worker), record_from_disk(recovery)]
    wire_collector(monkeypatch, tmp_path, [phase(BEAD, assignee=LANE)], records)

    facts = collect_stranded_work_input(PROJECT, now=NOW)
    [verdict] = reduce_stranded_work(facts).verdicts

    assert verdict.state == "stranded"
    assert (verdict.last_turn, verdict.last_turn_artifact_dir) == (ORIGIN_NAME, worker)
