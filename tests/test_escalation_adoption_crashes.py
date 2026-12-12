"""Escalation pipes through the real dispatcher and detached recovery.

Each test stops an adoption part-way and checks that exactly one owner is left:
the successor once it launched, otherwise the human boundary.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase.agent._escalation_publish_fallback import maybe_write_fallback_intent
from sase.agent.escalation_ledger import (
    cancel_incident,
    fail_incident,
    incident_by_id,
)
from sase.agent.escalation_publish import PublishedBoundary
from sase.agent.staged_handoff import (
    acquire_adoption_lock,
    read_adoption_receipt,
    read_staged_successor,
    successor_prompt_digest,
    update_staged_successor_locked,
    write_adoption_receipt,
    write_staged_handoff,
    write_staged_handoff_response,
    write_staged_successor_locked,
    write_successor_prompt,
)
from sase.axe._run_agent_exec_staged_recovery_shared import (
    adopted_stage_needs_delivery,
)
from sase.axe.run_agent_exec_staged import dispatch_completed_staged_handoff
from sase.axe.run_agent_exec_staged_recovery import recover_staged_handoff
from sase.notifications.store import load_notifications
from tests._escalation_helpers import reserve_incident, withheld_questions
from tests.test_questions_pipe_staged_adoption import (
    _continuation_from_custody,
    _overwrite_payload,
    _patch_pipe_successor_setup,
)
from tests.test_staged_custody_adoption import _settled_carry_artifacts
from tests.test_staged_recovery_service import (
    STAGED_ID,
    _record,
    _settle_ok,
    _write_meta,
)

INCIDENT = "inc-crash"
RESERVED_AT = 1_765_500_000.0


@pytest.fixture(autouse=True)
def _runner_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setenv("SASE_AGENT", "1")


def _pipe_payload(
    boundary: dict[str, Any], *, trigger: str = "question"
) -> dict[str, Any]:
    return {
        "prompt": "take over the withheld work",
        "reason": "escalate",
        "model": None,
        "name_token": None,
        "fresh": False,
        "pipe_depth": 0,
        "escalation": {
            "incident_id": INCIDENT,
            "trigger": trigger,
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "predecessor": "agent",
            "payload": boundary,
        },
    }


def _stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    boundary: dict[str, Any],
    *,
    trigger: str = "question",
) -> tuple[Path, str]:
    """Stage a settled escalation pipe with its real reserved incident."""
    artifacts, record = _settled_carry_artifacts(tmp_path, monkeypatch, kind="pipe")
    _overwrite_payload(artifacts, record, _pipe_payload(boundary, trigger=trigger))
    staged_id = str(record["staged_id"])
    reserve_incident(
        INCIDENT, boundary, at=RESERVED_AT, trigger=trigger, staged_id=staged_id
    )
    return artifacts, staged_id


def _state() -> str:
    incident = incident_by_id(INCIDENT)
    assert incident is not None
    return str(incident["state"])


def _never_publish(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "sase.agent.escalation_adopt.publish_withheld_boundary",
        lambda *_a, **_k: pytest.fail("a launched escalation must not open a gate"),
    )


def test_error_before_the_prompt_is_stored_continues_as_the_successor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts, staged_id = _stage(
        tmp_path, monkeypatch, {"questions": withheld_questions()}
    )
    successor, created = _patch_pipe_successor_setup(monkeypatch, tmp_path, artifacts)
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_handoff._store_followup_prompt_artifact",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("disk full")),
    )
    _never_publish(monkeypatch)
    continuation = _continuation_from_custody(tmp_path, artifacts)

    result = dispatch_completed_staged_handoff(str(artifacts), continuation)

    assert result is not None and result.adopted
    assert result.outcome is None
    assert created == [str(successor)]
    assert continuation.state.current_artifacts_dir == str(successor)
    assert "take over the withheld work" in continuation.state.current_prompt
    record = read_staged_successor(str(artifacts), staged_id=staged_id)
    assert record is not None and record["delivery_state"] == "created"
    assert _state() == "launched"


def test_error_before_the_loop_moved_still_finds_the_created_successor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts, _staged_id = _stage(
        tmp_path, monkeypatch, {"questions": withheld_questions()}
    )
    successor, _created = _patch_pipe_successor_setup(monkeypatch, tmp_path, artifacts)
    from sase.axe import run_agent_exec_pipe_handoff as handoff

    create = handoff.create_followup_artifacts

    def create_then_fail(*args: Any, **kwargs: Any) -> str:
        create(*args, **kwargs)
        raise OSError("index update failed")

    monkeypatch.setattr(handoff, "create_followup_artifacts", create_then_fail)
    _never_publish(monkeypatch)
    continuation = _continuation_from_custody(tmp_path, artifacts)

    result = dispatch_completed_staged_handoff(str(artifacts), continuation)

    assert result is not None and result.adopted
    assert continuation.state.current_artifacts_dir == str(successor)
    assert "take over the withheld work" in continuation.state.current_prompt


def test_unrestorable_successor_raises_instead_of_opening_a_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts, _staged_id = _stage(
        tmp_path, monkeypatch, {"questions": withheld_questions()}
    )
    _patch_pipe_successor_setup(monkeypatch, tmp_path, artifacts)
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_handoff._store_followup_prompt_artifact",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("disk full")),
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe.restore_staged_pipe_successor",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("unproven successor")),
    )
    _never_publish(monkeypatch)

    with pytest.raises(RuntimeError, match="unproven successor"):
        dispatch_completed_staged_handoff(
            str(artifacts), _continuation_from_custody(tmp_path, artifacts)
        )


def test_detached_owner_ends_the_origin_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts, staged_id = _stage(
        tmp_path, monkeypatch, {"questions": withheld_questions()}
    )
    successor, _created = _patch_pipe_successor_setup(monkeypatch, tmp_path, artifacts)
    _never_publish(monkeypatch)
    from sase.axe import run_agent_exec_pipe_handoff as handoff

    def deliver_detached(*args: Any, **kwargs: Any) -> None:
        continue_as_successor(*args, **kwargs)
        for state in ("created", "submitted"):
            update_staged_successor_locked(
                str(artifacts), staged_id, delivery_state=state
            )
        raise RuntimeError("the detached launch already owns this successor")

    continue_as_successor = handoff.continue_as_successor
    monkeypatch.setattr(handoff, "continue_as_successor", deliver_detached)

    result = dispatch_completed_staged_handoff(
        str(artifacts), _continuation_from_custody(tmp_path, artifacts)
    )

    assert result is not None and result.adopted
    assert result.outcome == "completed"
    receipt = read_adoption_receipt(str(artifacts))
    assert receipt is not None
    assert receipt["refs"]["loop_outcome"] == "completed"
    assert receipt["refs"]["successor_artifacts_dir"] == str(successor)
    assert _state() == "launched"


def test_empty_voluntary_fallback_ends_the_turn_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts, _staged_id = _stage(
        tmp_path, monkeypatch, {"reason": "stuck"}, trigger="voluntary"
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe.handle_staged_pipe_marker",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("provider gone")),
    )

    first = dispatch_completed_staged_handoff(
        str(artifacts), _continuation_from_custody(tmp_path, artifacts)
    )
    replay = dispatch_completed_staged_handoff(
        str(artifacts), _continuation_from_custody(tmp_path, artifacts)
    )

    assert first is not None and first.adopted
    assert first.outcome == "failed"
    assert replay is not None and replay.already_adopted
    assert replay.outcome == "failed"
    assert _state() == "failed"
    assert len(load_notifications()) == 1


def test_fallback_gate_is_recorded_on_a_valid_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The receipt contract is real here: a rejected ref would fail the run."""
    artifacts, _staged_id = _stage(
        tmp_path, monkeypatch, {"questions": withheld_questions()}
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe.handle_staged_pipe_marker",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError()),
    )
    monkeypatch.setattr(
        "sase.agent.escalation_adopt.publish_withheld_boundary",
        lambda *_a, **_k: PublishedBoundary(
            kind="question",
            gate_id="gate-1",
            gate_artifacts_dir="/artifacts/gate",
            outcome="gated",
        ),
    )

    result = dispatch_completed_staged_handoff(
        str(artifacts), _continuation_from_custody(tmp_path, artifacts)
    )

    assert result is not None and result.adopted
    assert result.outcome == "gated"
    receipt = read_adoption_receipt(str(artifacts))
    assert receipt is not None
    assert receipt["refs"] == {
        "loop_outcome": "gated",
        "escalation_fallback": "true",
        "escalation_failed": "RuntimeError",
        "gate_artifacts_dir": "/artifacts/gate",
    }
    assert _state() == "failed"


@pytest.mark.parametrize(
    ("end", "headline"),
    [
        (cancel_incident, "escalation stopped"),
        (fail_incident, "escalation failed: prior adoption failure"),
    ],
)
def test_ended_incident_never_launches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, end: Any, headline: str
) -> None:
    artifacts, _staged_id = _stage(
        tmp_path, monkeypatch, {"reason": "stuck"}, trigger="voluntary"
    )
    end(INCIDENT, "ended before adoption")
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe.handle_staged_pipe_marker",
        lambda *_a, **_k: pytest.fail("an ended escalation must not launch"),
    )

    result = dispatch_completed_staged_handoff(
        str(artifacts), _continuation_from_custody(tmp_path, artifacts)
    )

    assert result is not None and result.outcome == "failed"
    assert headline in load_notifications()[0].notes


# --- detached recovery ------------------------------------------------------


def _prepared_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, delivery_state: str
) -> tuple[Path, list[str]]:
    """Write a dead origin whose pipe has a prepared successor and no receipt."""
    origin = tmp_path / "20261028120000"
    origin.mkdir()
    record = _record(tmp_path, kind="pipe")
    record["payload"] = _pipe_payload({"questions": withheld_questions()})
    write_staged_handoff(record, artifacts_dir=str(origin))
    write_staged_handoff_response(STAGED_ID, "response", artifacts_dir=str(origin))
    _write_meta(origin, pid=999999)
    _settle_ok(monkeypatch)
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_recovery.observe_runner",
        lambda *_a, **_k: "dead",
    )
    reserve_incident(
        INCIDENT,
        {"questions_json": withheld_questions()},
        at=RESERVED_AT,
        staged_id=STAGED_ID,
    )
    prompt = write_successor_prompt(origin, "take over")
    child = tmp_path / "20261028120001"
    with acquire_adoption_lock(origin):
        write_staged_successor_locked(
            {
                "schema_version": 1,
                "staged_id": STAGED_ID,
                "kind": "pipe",
                "origin_artifacts_dir": str(origin),
                "delivery_state": delivery_state,
                "successor": {
                    "agent_name": "agent--esc",
                    "role_suffix": "--esc",
                    "artifacts_dir": str(child),
                    "artifacts_timestamp": child.name,
                    "launch_timestamp": child.name,
                    "launch_identity": f"{STAGED_ID}:{child.name}",
                    "prompt_ref": str(prompt),
                    "prompt_digest": successor_prompt_digest(prompt.read_text()),
                    "project_name": "proj",
                    "project_file": str(tmp_path / "proj.sase"),
                    "origin_artifacts_timestamp": origin.name,
                    "cl_name": "agent",
                    "workspace_dir": str(tmp_path),
                    "workspace_num": 1,
                    "is_home_mode": False,
                    "model": "model",
                    "provider": "provider",
                    "relationships": {},
                    "continuation_refs": {},
                    "loop_state": {},
                },
            },
            artifacts_dir=origin,
        )
    delivered: list[str] = []

    def deliver(origin_dir: str, _staged_id: str, **_kwargs: Any) -> Any:
        from sase.axe.run_agent_successor import SuccessorDeliveryResult

        delivered.append(origin_dir)
        return SuccessorDeliveryResult("terminal", "agent--esc", str(child))

    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_recovery_deliver."
        "deliver_staged_successor_detached",
        deliver,
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_recovery_deliver._persist_escalation_delivery",
        lambda *_a: None,
    )
    return origin, delivered


def _write_marker(origin: Path) -> None:
    maybe_write_fallback_intent(
        str(origin),
        incident={},
        incident_id=INCIDENT,
        gate_id="gate-1",
        headline="escalation failed: provider gone",
        staged_id=STAGED_ID,
        kind="questions",
        gate_artifacts_dir="/artifacts/gate",
    )


@pytest.mark.parametrize("evidence", ["marker", "failed", "cancelled"])
def test_recovery_launches_nothing_after_the_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, evidence: str
) -> None:
    origin, delivered = _prepared_stage(
        tmp_path, monkeypatch, delivery_state="prepared"
    )
    if evidence == "marker":
        _write_marker(origin)
    elif evidence == "failed":
        fail_incident(INCIDENT, "provider gone")
    else:
        cancel_incident(INCIDENT, "escalation stopped")

    result = recover_staged_handoff(str(origin), mode="explicit")
    again = recover_staged_handoff(str(origin), mode="automatic")

    assert delivered == []
    assert result.adopted and not result.already_adopted
    assert again.adopted and again.already_adopted
    receipt = read_adoption_receipt(str(origin))
    assert receipt is not None and receipt["outcome"] == "adopted"
    assert receipt["refs"]["escalation_fallback"] == "true"
    if evidence == "marker":
        assert receipt["refs"]["gate_artifacts_dir"] == "/artifacts/gate"


def test_adopted_but_never_started_successor_is_withdrawn_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin, delivered = _prepared_stage(tmp_path, monkeypatch, delivery_state="created")
    write_adoption_receipt(
        {
            "staged_id": STAGED_ID,
            "adopted_at": "2026-10-28T12:01:00Z",
            "outcome": "adopted",
            "refs": {"successor_artifacts_dir": str(tmp_path / "20261028120001")},
        },
        artifacts_dir=str(origin),
    )
    fail_incident(INCIDENT, "successor lost")

    result = recover_staged_handoff(str(origin), mode="automatic")

    assert delivered == []
    assert result.adopted and result.already_adopted
    receipt = read_adoption_receipt(str(origin))
    assert not adopted_stage_needs_delivery(receipt, "pipe")


@pytest.mark.parametrize("started", [False, True])
def test_recovery_still_delivers_when_the_successor_owns_the_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, started: bool
) -> None:
    origin, delivered = _prepared_stage(
        tmp_path, monkeypatch, delivery_state="started" if started else "prepared"
    )
    if started:
        # It ran and failed: that is its outcome, not a withdrawn launch.
        fail_incident(INCIDENT, "failed")

    result = recover_staged_handoff(str(origin), mode="explicit")

    assert delivered == [str(origin)]
    assert result.adopted
    receipt = json.loads(json.dumps(read_adoption_receipt(str(origin))))
    assert "escalation_fallback" not in receipt["refs"]
