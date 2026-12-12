"""Unmocked withheld-boundary publisher coverage."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

import sase.scripts.sase_chop_escalation_chop as chop
from sase.ace.tui.actions.agents._escalation_actions import _publish_withheld_gate
from sase.ace.tui.models.agent import Agent, AgentType
from sase.agent.escalation_adopt import (
    adopt_escalation_empty_fallback,
    adopt_escalation_plan_fallback,
    adopt_escalation_questions_fallback,
)
from sase.agent.escalation_ledger import (
    boundary_gate_id,
    boundary_was_published,
    claim_boundary_publishing,
)
from sase.agent.escalation_publish import publish_withheld_boundary
from sase.axe.run_agent_exec import LoopState
from sase.axe.run_agent_exec_staged import StagedInlineContinuation
from sase.axe.run_agent_exec_staged_adopters import _adopt_pipe
from sase.core.paths import sase_projects_dir
from sase.gate_turn.store import find_gate_turn_by_gate_id, list_gate_turns
from sase.notification_gates.executor import execute_gate_selection
from sase.notifications.store import load_notifications
from tests._axe_run_agent_exec_helpers import make_exec_ctx
from tests.monitor._fixtures import make_starter_agent, write_project_file
from tests.plan_command_handler_helpers import VALID_TALE

PROJECT = "esc-pub"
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
    incident_id: str,
    *,
    origin_dir: str,
    staged_id: str | None = "stage-q",
    trigger: str = "question",
    questions_key: str = "questions_json",
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "predecessor_artifacts_dir": origin_dir,
        questions_key: _questions(),
        "asker_rank": {"rung": "@medium", "policy_digest": "v1"},
    }
    incident: dict[str, Any] = {
        "incident_id": incident_id,
        "trigger": trigger,
        "predecessor": AGENT_NAME,
        "state": "failed",
        "reason": "successor failed",
        "payload": payload,
    }
    if staged_id:
        incident["staged_identity"] = staged_id
    return incident


def _plan_incident(
    incident_id: str,
    *,
    origin_dir: str,
    draft_path: str,
    staged_id: str | None = "stage-p",
    trigger: str = "tale_plan",
) -> dict[str, Any]:
    incident: dict[str, Any] = {
        "incident_id": incident_id,
        "trigger": trigger,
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
    }
    if staged_id:
        incident["staged_identity"] = staged_id
    return incident


def _project_file() -> str:
    return str(sase_projects_dir() / PROJECT / f"{PROJECT}.gp")


def _continuation(origin_dir: str, tmp_path: Path) -> StagedInlineContinuation:
    ctx = replace(
        make_exec_ctx(tmp_path, is_home_mode=False, project_name=PROJECT),
        artifacts_dir=origin_dir,
        agent_name=AGENT_NAME,
        project_file=_project_file(),
    )
    state = LoopState(
        current_prompt="implement the change",
        current_role_suffix="--code",
        current_artifacts_dir=origin_dir,
        loop_outcome="completed",
        sdd_spec_path=None,
        original_prompt="implement the change",
    )
    return StagedInlineContinuation(ctx=ctx, state=state)


def _staged_record(
    incident: dict[str, Any],
    *,
    staged_id: str,
    prompt: str = "take over the withheld work",
) -> dict[str, Any]:
    return {
        "staged_id": staged_id,
        "kind": "pipe",
        "payload": {
            "prompt": prompt,
            "escalation": {
                "incident_id": incident["incident_id"],
                "trigger": incident["trigger"],
                "from_rung": "@medium",
                "to_rung": "@large",
                "predecessor": AGENT_NAME,
                "payload": dict(incident["payload"]),
            },
        },
    }


def _predecessor(origin_dir: str) -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=AGENT_NAME,
        project_file=_project_file(),
        status="RUNNING",
        start_time=datetime(2026, 12, 12, 10, 0, 0),
        agent_name=AGENT_NAME,
        raw_suffix=TIMESTAMP,
        artifacts_dir=origin_dir,
    )


def _gates() -> list[Any]:
    return list_gate_turns(project=PROJECT)


def _gate_request(gate_id: str) -> dict[str, Any]:
    record = find_gate_turn_by_gate_id(PROJECT, gate_id)
    assert record is not None
    assert record.bundle_path is not None
    return json.loads((Path(record.bundle_path) / "request.json").read_text())


def _answer_question_gate(gate_id: str) -> None:
    record = find_gate_turn_by_gate_id(PROJECT, gate_id)
    assert record is not None
    assert record.gate_state == "pending"
    assert record.kind == "question"
    assert record.bundle_path is not None
    execute_gate_selection(
        Path(record.bundle_path),
        ["submit"],
        {
            "answers": [
                {
                    "question": "Ship the withheld change?",
                    "selected": ["Yes"],
                    "custom_feedback": None,
                }
            ],
            "global_note": "ship it",
        },
        feedback="ship it",
        source="test",
    )


def test_chop_failed_question_produces_answerable_gate(origin: str) -> None:
    incident = _question_incident("inc-chop-q", origin_dir=origin)
    published = chop._publish_boundary(incident, now=NOW)

    assert published is True
    gate_id = boundary_gate_id("inc-chop-q")
    record = find_gate_turn_by_gate_id(PROJECT, gate_id)
    assert record is not None
    assert record.kind == "question"
    request = _gate_request(gate_id)
    questions = request["payload"]["questions"]
    assert questions[0]["question"] == "Ship the withheld change?"
    assert [option["label"] for option in questions[0]["options"]] == ["Yes", "No"]
    action_data = request["presentation"]["action_data"]
    assert (
        action_data["escalation_unavailable"] == "escalation failed: successor failed"
    )
    assert action_data["asker_rung"] == "@medium"
    _answer_question_gate(gate_id)


def test_fallback_then_chop_publishes_exactly_one_question_gate(
    origin: str, tmp_path: Path
) -> None:
    incident = _question_incident("inc-fallback-q", origin_dir=origin)
    continuation = _continuation(origin, tmp_path)
    adopt_escalation_questions_fallback(
        _staged_record(incident, staged_id="stage-q"),
        continuation.ctx,
        continuation,
        "provider reply",
        reason="provider gone",
    )
    assert len(_gates()) == 1
    replayed = chop._publish_boundary(
        {**incident, "state": "failed", "reason": "provider gone"},
        now=NOW,
    )
    assert replayed is False
    assert len(_gates()) == 1
    assert boundary_was_published("inc-fallback-q")
    request = _gate_request(boundary_gate_id("inc-fallback-q"))
    assert (
        request["presentation"]["action_data"]["escalation_unavailable"]
        == "escalation failed: provider gone"
    )


def test_ask_now_then_chop_publishes_exactly_one_question_gate(origin: str) -> None:
    incident = _question_incident("inc-ask-q", origin_dir=origin, staged_id=None)
    _publish_withheld_gate(incident, predecessor=_predecessor(origin))
    assert len(_gates()) == 1
    replayed = chop._publish_boundary(
        {**incident, "state": "cancelled", "reason": "ask now"},
        now=NOW,
    )
    assert replayed is False
    assert len(_gates()) == 1
    request = _gate_request(boundary_gate_id("inc-ask-q"))
    assert (
        request["presentation"]["action_data"]["escalation_unavailable"]
        == "escalation stopped"
    )


def test_crash_between_claim_and_publish_replays_questions(origin: str) -> None:
    incident = _question_incident("inc-crash-q", origin_dir=origin)
    claim_boundary_publishing("inc-crash-q", kind="question")
    assert boundary_was_published("inc-crash-q") is False
    first = publish_withheld_boundary(
        incident,
        headline="escalation failed: successor failed",
        now=NOW,
        origin_artifacts_dir=origin,
    )
    assert first is not None
    assert first.created is True
    assert len(_gates()) == 1
    second = publish_withheld_boundary(
        incident,
        headline="escalation failed: successor failed",
        now=NOW,
        origin_artifacts_dir=origin,
    )
    assert second is not None
    assert second.created is False
    assert second.gate_id == first.gate_id == boundary_gate_id("inc-crash-q")
    assert len(_gates()) == 1


def test_crash_between_claim_and_publish_replays_plans(
    origin: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sase.file_references.format_with_prettier", lambda raw: raw)
    draft = tmp_path / "draft.md"
    draft.write_text(VALID_TALE, encoding="utf-8")
    incident = _plan_incident("inc-crash-p", origin_dir=origin, draft_path=str(draft))
    claim_boundary_publishing("inc-crash-p", kind="plan")
    assert boundary_was_published("inc-crash-p") is False
    first = publish_withheld_boundary(
        incident,
        headline="escalation failed: successor failed",
        now=NOW,
        origin_artifacts_dir=origin,
    )
    assert first is not None
    assert first.created is True
    assert first.kind == "plan"
    assert first.archived_plan_path is not None
    assert Path(first.archived_plan_path).is_file()
    assert len(_gates()) == 1
    second = publish_withheld_boundary(
        incident,
        headline="escalation failed: successor failed",
        now=NOW,
        origin_artifacts_dir=origin,
    )
    assert second is not None
    assert second.created is False
    assert second.gate_id == first.gate_id
    assert len(_gates()) == 1
    request = _gate_request(first.gate_id)
    assert request["kind"] == "plan"
    assert (
        request["presentation"]["action_data"]["escalation_unavailable"]
        == "escalation failed: successor failed"
    )


def test_voluntary_plan_fallback_publishes_plan_gate(
    origin: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sase.file_references.format_with_prettier", lambda raw: raw)
    draft = tmp_path / "voluntary.md"
    draft.write_text(VALID_TALE, encoding="utf-8")
    incident = _plan_incident(
        "inc-vol-p",
        origin_dir=origin,
        draft_path=str(draft),
        trigger="voluntary",
        staged_id="stage-vol-p",
    )
    continuation = _continuation(origin, tmp_path)
    adopt_escalation_plan_fallback(
        _staged_record(incident, staged_id="stage-vol-p"),
        continuation.ctx,
        continuation,
        "provider reply",
        reason="provider gone",
    )
    gates = _gates()
    assert len(gates) == 1
    assert gates[0].kind == "plan"
    replayed = chop._publish_boundary(
        {**incident, "state": "failed", "reason": "provider gone"},
        now=NOW,
    )
    assert replayed is False
    assert len(_gates()) == 1


def test_voluntary_empty_fallback_publishes_notification(
    origin: str, tmp_path: Path
) -> None:
    incident = {
        "incident_id": "inc-vol-empty",
        "trigger": "voluntary",
        "predecessor": AGENT_NAME,
        "state": "failed",
        "payload": {
            "predecessor_artifacts_dir": origin,
            "reason": "need a stronger model",
        },
        "staged_identity": "stage-vol-empty",
    }
    continuation = _continuation(origin, tmp_path)
    adopt_escalation_empty_fallback(
        _staged_record(incident, staged_id="stage-vol-empty"),
        continuation.ctx,
        continuation,
        "provider reply",
        reason="provider gone",
    )
    assert _gates() == []
    notes = load_notifications()
    matching = [
        note for note in notes if "escalation" in note.tags and "boundary" in note.tags
    ]
    assert len(matching) == 1
    joined = " ".join(matching[0].notes)
    assert "inc-vol-empty" in joined
    assert "escalation failed: provider gone" in joined
    replayed = chop._publish_boundary(
        {**incident, "state": "failed", "reason": "provider gone"},
        now=NOW,
    )
    assert replayed is False
    assert (
        len(
            [
                note
                for note in load_notifications()
                if "escalation" in note.tags and "boundary" in note.tags
            ]
        )
        == 1
    )


def test_adopt_pipe_routes_voluntary_plan_and_empty_payload(
    origin: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sase.file_references.format_with_prettier", lambda raw: raw)
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe.handle_staged_pipe_marker",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("provider gone")),
    )
    draft = tmp_path / "pipe-vol.md"
    draft.write_text(VALID_TALE, encoding="utf-8")
    continuation = _continuation(origin, tmp_path)
    plan_incident = _plan_incident(
        "inc-pipe-vol-p",
        origin_dir=origin,
        draft_path=str(draft),
        trigger="voluntary",
        staged_id="stage-pipe-vol-p",
    )
    plan_outcome = _adopt_pipe(
        _staged_record(plan_incident, staged_id="stage-pipe-vol-p"),
        {"name": f"{AGENT_NAME}--code", "agent_session": AGENT_NAME},
        continuation,
        "reply",
    )
    assert plan_outcome.refs["escalation_fallback"] is True
    assert len(_gates()) == 1
    assert _gates()[0].kind == "plan"

    empty_incident = {
        "incident_id": "inc-pipe-vol-empty",
        "trigger": "voluntary",
        "predecessor": AGENT_NAME,
        "state": "failed",
        "payload": {"predecessor_artifacts_dir": origin},
        "staged_identity": "stage-pipe-vol-empty",
    }
    empty_outcome = _adopt_pipe(
        _staged_record(empty_incident, staged_id="stage-pipe-vol-empty"),
        {"name": f"{AGENT_NAME}--code", "agent_session": AGENT_NAME},
        continuation,
        "reply",
    )
    assert empty_outcome.refs["escalation_fallback"] is True
    assert len(_gates()) == 1
    assert any(
        "inc-pipe-vol-empty" in " ".join(note.notes) for note in load_notifications()
    )


def test_missing_origin_returns_none_and_stays_unpublished() -> None:
    incident = {
        "incident_id": "inc-missing-origin",
        "trigger": "question",
        "state": "failed",
        "payload": {"questions_json": _questions()},
    }
    result = publish_withheld_boundary(
        incident,
        headline="escalation failed: successor failed",
        now=NOW,
    )
    assert result is None
    assert boundary_was_published("inc-missing-origin") is False
    assert _gates() == []
