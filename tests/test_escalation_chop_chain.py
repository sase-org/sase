"""Chop verdicts over the real ledger and real successor artifacts."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from sase.agent.escalation_ledger import boundary_gate_id
from sase.gate_turn.member import create_gate_turn_member
from sase.gate_turn.store import list_gate_turns
from sase.notification_gates.model_turn import GateTurnSpec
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
    lineage_meta,
    make_member,
    rebuild_index,
    reserve_incident,
    update_json,
    withheld_questions,
)
from tests.monitor._fixtures import DEAD_PID


@pytest.fixture(autouse=True)
def _creator_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    prepare_creator_environment(monkeypatch)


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
    launched_question(successor_done=successor_done)
    _gate_member()

    counts = reconcile_incident()

    assert incident_state()[0] == "launched"
    assert counts.failed == 0
    assert _republished() == []


def test_settled_gate_waits_for_its_pending_followup_then_fails() -> None:
    launched_question(successor_done={"outcome": "gated"})
    gate = _gate_member()
    _settle_gate(gate, ended_at=NOW - 30)

    counts = reconcile_incident()
    assert incident_state()[0] == "launched"
    assert counts.deferred == 1

    counts = reconcile_incident(now=NOW + 300)
    assert incident_state() == ("failed", "gate follow-up never launched")
    assert counts.failed == 1
    assert _republished() == [boundary_gate_id(INCIDENT)]


def test_settled_gate_with_failed_followup_fails_immediately() -> None:
    launched_question(successor_done={"outcome": "gated"})
    gate = _gate_member()
    _settle_gate(gate, ended_at=NOW - 1, gate_followup_outcome="not-launchable")

    counts = reconcile_incident()

    assert incident_state() == ("failed", "gate follow-up failed")
    assert counts.failed == 1
    assert _republished() == [boundary_gate_id(INCIDENT)]


def test_failed_followup_with_a_live_retry_still_defers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launched_question(successor_done={"outcome": "gated"})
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

    assert reconcile_incident().deferred == 1
    assert incident_state()[0] == "launched"


@pytest.mark.parametrize("followup_outcome", [None, "launched", "suppressed"])
def test_settled_gate_without_an_owed_followup_resolves(
    followup_outcome: str | None,
) -> None:
    launched_question(successor_done={"outcome": "gated"})
    owes_nothing = followup_outcome is None
    gate = _gate_member(next_action=None if owes_nothing else "Carry on.")
    fields = {} if owes_nothing else {"gate_followup_outcome": followup_outcome}
    _settle_gate(gate, ended_at=NOW - 1, **fields)

    counts = reconcile_incident()

    assert incident_state()[0] == "resolved"
    assert counts.reconciled == 1
    assert _republished() == []


def test_dead_head_without_a_done_marker_is_lost() -> None:
    launched_question(successor_done=None)

    counts = reconcile_incident()

    assert incident_state() == ("failed", "successor lost")
    assert counts.failed == 1
    assert _republished() == [boundary_gate_id(INCIDENT)]


def test_live_successor_and_fresh_dead_successor_both_wait() -> None:
    from sase.core.process_identity import process_identity_token

    successor = launched_question(successor_done=None)
    meta = Path(successor) / "agent_meta.json"
    live = os.getpid()
    update_json(meta, pid=live, process_identity=process_identity_token(live))
    reconcile_incident()
    assert incident_state()[0] == "launched"

    update_json(meta, pid=DEAD_PID, process_identity=None)
    counts = reconcile_incident(now=LAUNCHED_AT + 60)
    assert counts.deferred == 1
    assert incident_state()[0] == "launched"


def test_recovering_failed_head_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    launched_question(successor_done={"outcome": "failed"})
    monkeypatch.setattr(
        "sase.bead._stranded_facts_members.recovery_in_flight", lambda _dir: True
    )

    reconcile_incident()

    assert incident_state()[0] == "launched"


def test_unreadable_facts_defer_instead_of_failing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launched_question(successor_done=None)

    def _unreadable(_record: object) -> dict[str, Any]:
        raise OSError("artifact store offline")

    monkeypatch.setattr("sase.bead._stranded_facts_members.member_facts", _unreadable)

    counts = reconcile_incident()

    assert incident_state()[0] == "launched"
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

    assert reconcile_incident().deferred == 1
    assert incident_state()[0] == "reserved"

    staged_path.unlink()
    reconcile_incident()
    assert incident_state() == ("failed", "escalation never adopted")
