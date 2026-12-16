"""Bounded retry and inbox fallback for withheld-boundary gate creation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import sase.gate_turn.transaction as transaction_mod
from sase.agent._escalation_publish_retry import retry_gate_id
from sase.agent.escalation_ledger import (
    boundary_gate_id,
    boundary_was_published,
    publishing_claim_for,
    update_publishing_claim,
)
from sase.gate_turn.store import list_gate_turns
from sase.notifications.store import load_notifications
from sase.scripts._escalation_chop_transitions import publish_boundary
from tests.monitor._fixtures import make_starter_agent, write_project_file
from tests.plan_command_handler_helpers import VALID_TALE

PROJECT = "esc-retry"
AGENT_NAME = "lane"
TIMESTAMP = "20261212120000"
NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def _drop_finalizer_owned_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SASE_FINALIZER_OWNED_TURN", raising=False)


@pytest.fixture
def origin(monkeypatch: pytest.MonkeyPatch) -> str:
    write_project_file(PROJECT)
    artifacts_dir = make_starter_agent(
        PROJECT,
        TIMESTAMP,
        AGENT_NAME,
        agent_session=AGENT_NAME,
        agent_session_role="root",
        cl_name=PROJECT,
    )
    monkeypatch.setenv("SASE_AGENT_NAME", AGENT_NAME)
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", artifacts_dir)
    monkeypatch.setenv("SASE_AGENT", "1")
    return artifacts_dir


def _questions() -> list[dict[str, Any]]:
    return [
        {
            "question": "Ship the withheld change?",
            "options": [{"label": "Yes"}, {"label": "No"}],
        }
    ]


def _question_incident(
    incident_id: str, *, origin_dir: str, trigger: str = "question"
) -> dict[str, Any]:
    return {
        "incident_id": incident_id,
        "trigger": trigger,
        "predecessor": AGENT_NAME,
        "state": "failed",
        "reason": "successor failed",
        "payload": {
            "predecessor_artifacts_dir": origin_dir,
            "questions_json": _questions(),
            "asker_rank": {"rung": "@medium", "policy_digest": "v1"},
        },
        "staged_identity": f"stage-{incident_id}",
    }


def _plan_incident(
    incident_id: str, *, origin_dir: str, draft_path: str
) -> dict[str, Any]:
    return {
        "incident_id": incident_id,
        "trigger": "tale_plan",
        "predecessor": AGENT_NAME,
        "state": "failed",
        "reason": "successor failed",
        "payload": {
            "predecessor_artifacts_dir": origin_dir,
            "plan_draft": {
                "draft_path": draft_path,
                "tier": "tale",
                "bead_association": {},
            },
            "asker_rank": {"rung": "@medium", "policy_digest": "v1"},
        },
        "staged_identity": f"stage-{incident_id}",
    }


def _fail_create_gate(
    monkeypatch: pytest.MonkeyPatch, *, times: int | None
) -> list[int]:
    """Fail ``create_gate`` inside the gate-turn transaction.

    ``times=None`` fails every call; otherwise the first *times* calls fail
    and the rest delegate to the real implementation.
    """
    real_create_gate = transaction_mod.create_gate
    calls: list[int] = []

    def flaky(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if times is None or len(calls) <= times:
            raise OSError("transient disk full")
        return real_create_gate(*args, **kwargs)

    monkeypatch.setattr(transaction_mod, "create_gate", flaky)
    return calls


def _visible() -> list[Any]:
    return [row for row in list_gate_turns(project=PROJECT) if row.bundle_path]


def _boundary_notes() -> list[Any]:
    return [
        note
        for note in load_notifications()
        if "escalation" in note.tags and "boundary" in note.tags
    ]


def test_one_shot_creation_failure_recovers_on_the_next_pass(
    origin: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fail_create_gate(monkeypatch, times=1)
    incident = _question_incident("inc-oneshot", origin_dir=origin)

    with pytest.raises(OSError):
        publish_boundary(incident, now=NOW)

    assert publish_boundary(incident, now=NOW + 60) is True

    visible = _visible()
    assert len(visible) == 1
    assert visible[0].gate_id == retry_gate_id("inc-oneshot", 1)
    assert boundary_was_published("inc-oneshot")
    claim = publishing_claim_for("inc-oneshot")
    assert claim is not None
    assert claim["attempt_gate_id"] == retry_gate_id("inc-oneshot", 1)

    # A further pass is a no-op: still exactly one visible decision.
    assert publish_boundary({**incident, "state": "failed"}, now=NOW + 120) is False
    assert len(_visible()) == 1
    assert len(list_gate_turns(project=PROJECT)) == 2


def test_crash_between_claim_and_creation_reuses_the_attempt(
    origin: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fail_create_gate(monkeypatch, times=1)
    incident = _question_incident("inc-crash", origin_dir=origin)

    with pytest.raises(OSError):
        publish_boundary(incident, now=NOW)

    # Simulate a crash after the retry claim but before its gate exists:
    # the attempt is claimed, yet no member row names it.
    update_publishing_claim(
        "inc-crash",
        attempt_index=1,
        attempt_gate_id=retry_gate_id("inc-crash", 1),
    )

    assert publish_boundary(incident, now=NOW + 60) is True

    visible = _visible()
    assert len(visible) == 1
    assert visible[0].gate_id == retry_gate_id("inc-crash", 1)
    claim = publishing_claim_for("inc-crash")
    assert claim is not None
    assert claim.get("attempt_index") == 1


def test_persistent_failure_falls_back_to_exactly_one_inbox_note(
    origin: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fail_create_gate(monkeypatch, times=None)
    incident = _question_incident("inc-persist", origin_dir=origin)

    with pytest.raises(OSError):
        publish_boundary(incident, now=NOW)
    with pytest.raises(OSError):
        publish_boundary(incident, now=NOW + 60)
    with pytest.raises(OSError):
        publish_boundary(incident, now=NOW + 120)

    # Retries exhausted: the withheld decision reaches the inbox instead.
    assert publish_boundary(incident, now=NOW + 180) is True

    rows = list_gate_turns(project=PROJECT)
    assert len(rows) == 3
    assert _visible() == []
    assert {row.gate_id for row in rows} == {
        boundary_gate_id("inc-persist"),
        retry_gate_id("inc-persist", 1),
        retry_gate_id("inc-persist", 2),
    }
    notes = _boundary_notes()
    assert len(notes) == 1
    joined = " ".join(notes[0].notes)
    assert "inc-persist" in joined
    assert "Ship the withheld change?" in joined
    assert boundary_was_published("inc-persist")

    # A further pass stays a no-op: one fallback, never a second gate.
    assert publish_boundary({**incident, "state": "failed"}, now=NOW + 240) is False
    assert len(list_gate_turns(project=PROJECT)) == 3
    assert len(_boundary_notes()) == 1


def test_persistent_plan_failure_fallback_carries_the_plan_file(
    origin: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sase.file_references.format_with_prettier", lambda raw: raw)
    _fail_create_gate(monkeypatch, times=None)
    draft = tmp_path / "draft.md"
    draft.write_text(VALID_TALE, encoding="utf-8")
    incident = _plan_incident("inc-plan", origin_dir=origin, draft_path=str(draft))

    with pytest.raises(OSError):
        publish_boundary(incident, now=NOW)
    with pytest.raises(OSError):
        publish_boundary(incident, now=NOW + 60)
    with pytest.raises(OSError):
        publish_boundary(incident, now=NOW + 120)
    assert publish_boundary(incident, now=NOW + 180) is True

    notes = _boundary_notes()
    assert len(notes) == 1
    joined = " ".join(notes[0].notes)
    assert "inc-plan" in joined
    assert "Withheld plan:" in joined
