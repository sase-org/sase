"""Chop verdicts for escalation chains that run through a monitor member."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.monitor.member import create_monitor_member
from tests._escalation_chop_chain_helpers import (
    INCIDENT,
    LAUNCHED_AT,
    NOW,
    PROJECT,
    incident_state,
    launched_question,
    prepare_creator_environment,
    reconcile_incident,
)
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
from tests.monitor._fixtures import DEAD_PID

MONITOR_NAME = f"{LANE}--mon"
FOLLOWUP_NAME = f"{LANE}--1"
FOLLOWUP_TS = "20991212999999"


@pytest.fixture(autouse=True)
def _creator_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    prepare_creator_environment(monkeypatch)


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
    launched_question(successor_done={"outcome": "monitored"})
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

    counts = reconcile_incident()

    assert incident_state()[0] == "launched"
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

    counts = reconcile_incident()

    assert incident_state()[0] == "launched"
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

    counts = reconcile_incident()

    assert incident_state()[0] == "resolved"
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

    counts = reconcile_incident()

    assert counts.deferred == 1
    assert incident_state()[0] == "launched"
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

    counts = reconcile_incident()

    assert incident_state()[0] == "failed"
    assert counts.failed == 1
