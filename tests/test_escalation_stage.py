"""Stage-time question escalation conversion."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.agent.escalation_ledger import EpisodeAlreadyReserved
from sase.agent.escalation_prompt import build_escalation_successor_prompt
from sase.agent.escalation_stage import (
    ESCALATION_NAME_TOKEN,
    StagedBoundary,
    forward_escalation_incident,
    stage_question_handoff,
)
from sase.agent.staged_handoff import build_questions_staged_record
from tests._escalation_helpers import write_stage_meta


def _patch_stage(
    monkeypatch: pytest.MonkeyPatch,
    *,
    decision: dict[str, object],
    reserved: dict[str, object] | None = None,
) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []

    class _Facts:
        policy = {
            "pipe_depth": 0,
            "incidents_used": 0,
            "ladder": [],
            "top_models": [],
        }
        model_facts: dict[str, object] = {}
        alias_candidates: dict[str, tuple[str, ...]] = {}

        def decision_request(self, trigger: str) -> dict[str, str]:
            return {"trigger": trigger}

    def fake_apply(
        event: dict[str, object], current: dict[str, object] | None = None
    ) -> dict[str, object]:
        events.append(dict(event))
        incident = dict(current or {})
        incident.update(dict(event))
        incident["state"] = {
            "reserve": "reserved",
            "fail_open": "fail_open",
            "forward": "forwarded",
            "resolve": "resolved",
            "fail": "failed",
            "launch": "launched",
        }.get(str(event.get("event")), "reserved")
        return {"incident": incident, "replayed": False}

    monkeypatch.setattr(
        "sase.agent._escalation_stage_questions.episode_key_for",
        lambda **kwargs: {
            "kind": "session_boundary",
            "session_id": kwargs["session_id"],
        },
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_questions.incident_for_episode",
        lambda _key: reserved,
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_questions.session_incident_count", lambda _sid: 0
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_questions.apply_incident_event", fake_apply
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_questions.escalation_decision",
        lambda _req: decision,
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_shared.capability_rank",
        lambda _req: {"rung": "@medium", "resolved_concrete": "claude/sonnet@high"},
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_shared.capability_rung_wire_schema_version",
        lambda: 1,
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_questions.gather_escalation_facts",
        lambda *_args, **_kwargs: _Facts(),
    )
    return events


def test_build_questions_staged_record_merges_extra_payload() -> None:
    record = build_questions_staged_record(
        questions=[{"question": "Pick one"}],
        extra_payload={
            "asker_rank": {"rung": "@xlarge"},
            "escalation_unavailable": "x",
        },
    )
    assert record["kind"] == "questions"
    assert record["payload"]["questions"][0]["question"] == "Pick one"
    assert record["payload"]["asker_rank"]["rung"] == "@xlarge"
    assert record["payload"]["escalation_unavailable"] == "x"


def test_successor_prompt_states_consent_and_takeover() -> None:
    prompt = build_escalation_successor_prompt(
        trigger="question",
        to_rung="@xlarge",
        from_rung="@medium",
        questions=[{"question": "Ship it?", "options": [{"label": "Yes"}]}],
    )
    assert "Take over the work" in prompt
    assert "Consent boundary" in prompt
    assert "sase questions" in prompt
    assert "sase pipe" in prompt
    assert "Findings you make are not user answers" in prompt
    assert "Ship it?" in prompt


def test_stage_question_handoff_reserves_before_pipe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    write_stage_meta(artifacts)
    events = _patch_stage(
        monkeypatch,
        decision={
            "verdict": "escalate",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "concrete": "claude/opus@xhigh",
            "provider_switched": False,
            "policy_digest": "v1",
        },
    )
    boundary = stage_question_handoff(
        artifacts_dir=str(artifacts),
        questions=[{"question": "Pick one", "options": [{"label": "A"}]}],
    )
    assert events[0]["event"] == "reserve"
    assert events[0]["staged_identity"] == boundary.record["staged_id"]
    assert boundary.record["kind"] == "pipe"
    assert boundary.record["payload"]["name_token"] == ESCALATION_NAME_TOKEN


def test_lineage_bearing_reask_forwards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    write_stage_meta(
        artifacts,
        escalation_lineage={
            "incident_id": "inc-1",
            "trigger": "question",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "predecessor": "sess--code",
        },
    )
    events: list[dict[str, object]] = []
    monkeypatch.setattr(
        "sase.agent._escalation_stage_lifecycle.incident_by_id",
        lambda _iid: {"incident_id": "inc-1", "state": "launched"},
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_lifecycle.apply_incident_event",
        lambda event, current=None: (
            events.append(dict(event)) or {"incident": {"state": "forwarded"}}
        ),
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_shared.capability_rank",
        lambda _req: {"rung": "@xlarge", "resolved_concrete": "claude/opus@xhigh"},
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_shared.capability_rung_wire_schema_version",
        lambda: 1,
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_questions.escalation_decision",
        lambda _req: {"policy_digest": "v1", "pinned_exempt": False},
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_questions.gather_escalation_facts",
        lambda *_a, **_k: type(
            "F",
            (),
            {
                "policy": {"ladder": [], "top_models": []},
                "model_facts": {},
                "alias_candidates": {},
                "decision_request": lambda _self, _trigger: {"trigger": "question"},
            },
        )(),
    )
    boundary = stage_question_handoff(
        artifacts_dir=str(artifacts),
        questions=[{"question": "Need a secret?"}],
        forward_category="secret",
    )
    assert boundary.record["kind"] == "questions"
    assert boundary.record["payload"]["forward_category"] == "secret"
    assert boundary.forward_incident_id == "inc-1"
    assert events == []
    forward_escalation_incident("inc-1", category="secret")
    assert events[0]["event"] == "forward"
    assert events[0]["category"] == "secret"


def test_question_reserved_replay_keeps_pipe_depth_and_policy_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    write_stage_meta(artifacts)
    asker_rank = {
        "trigger": "question",
        "budget_used": 1,
        "pipe_depth": 3,
        "policy_digest": "original-digest",
    }
    reserved = {
        "incident_id": "inc-original",
        "state": "reserved",
        "staged_identity": "stage-original",
        "trigger": "question",
        "from_rung": "@medium",
        "to_rung": "@xlarge",
        "concrete": "claude/opus@xhigh",
        "predecessor": "sess--code",
        "payload": {
            "questions_json": [{"question": "Pick one"}],
            "pipe_depth": 3,
            "asker_rank": asker_rank,
        },
    }
    _patch_stage(
        monkeypatch,
        decision={"verdict": "fail_open", "reason": "session budget spent"},
        reserved=reserved,
    )

    boundary = stage_question_handoff(
        artifacts_dir=str(artifacts),
        questions=[{"question": "Pick one"}],
    )

    assert boundary.record["kind"] == "pipe"
    assert boundary.record["payload"]["pipe_depth"] == 3
    assert (
        boundary.record["payload"]["escalation"]["payload"]["asker_rank"] == asker_rank
    )
    assert boundary.record["staged_id"] == "stage-original"


def test_question_reserved_replay_at_floor_uses_human_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    write_stage_meta(artifacts)
    reserved = {
        "incident_id": "inc-original",
        "state": "reserved",
        "staged_identity": "stage-original",
        "trigger": "question",
        "to_rung": "@xlarge",
        "concrete": "claude/opus@xhigh",
        "payload": {"questions_json": [{"question": "Pick one"}]},
    }
    _patch_stage(
        monkeypatch,
        decision={"verdict": "proceed", "from_rung": "@xlarge"},
        reserved=reserved,
    )

    boundary = stage_question_handoff(
        artifacts_dir=str(artifacts),
        questions=[{"question": "Pick one"}],
    )

    assert boundary.record["kind"] == "questions"
    assert boundary.forward_incident_id == "inc-original"


def test_question_gate_records_applied_policy_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    write_stage_meta(artifacts)
    _patch_stage(
        monkeypatch,
        decision={
            "verdict": "fail_open",
            "reason": "session escalation budget spent",
            "policy_digest": "applied-digest",
            "from_rung": "@medium",
        },
    )

    class _AppliedFacts:
        policy = {
            "pipe_depth": 4,
            "incidents_used": 2,
            "ladder": [],
            "top_models": [],
        }
        model_facts: dict[str, object] = {}
        alias_candidates: dict[str, tuple[str, ...]] = {}

        def decision_request(self, trigger: str) -> dict[str, str]:
            return {"trigger": trigger}

    monkeypatch.setattr(
        "sase.agent._escalation_stage_questions.session_incident_count", lambda _sid: 2
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_questions.gather_escalation_facts",
        lambda *_args, **_kwargs: _AppliedFacts(),
    )
    boundary = stage_question_handoff(
        artifacts_dir=str(artifacts),
        questions=[{"question": "Pick one"}],
    )
    rank = boundary.record["payload"]["asker_rank"]
    assert rank["trigger"] == "question"
    assert rank["budget_used"] == 2
    assert rank["pipe_depth"] == 4
    assert rank["policy_digest"] == "applied-digest"
    assert rank["decision"] == "fail_open"


def test_failed_questions_handoff_write_does_not_forward(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.staged_handoff import StagedHandoffError
    from sase.main.questions_command_handler import _handle_questions_after_guard

    order: list[str] = []
    boundary = StagedBoundary(
        record={"kind": "questions", "staged_id": "stage-1"},
        message="staged",
        forward_incident_id="inc-1",
        forward_category="secret",
    )
    monkeypatch.setattr(
        "sase.agent.escalation_stage.stage_question_handoff",
        lambda **_kwargs: boundary,
    )
    monkeypatch.setattr(
        "sase.agent.staged_handoff.write_staged_handoff",
        lambda *_args, **_kwargs: (
            order.append("write")
            or (_ for _ in ()).throw(StagedHandoffError("write failed"))
        ),
    )
    monkeypatch.setattr(
        "sase.agent.escalation_stage.forward_escalation_incident",
        lambda *_args, **_kwargs: order.append("forward"),
    )

    with pytest.raises(SystemExit) as exc_info:
        _handle_questions_after_guard(
            '[{"question":"Pick one"}]',
            artifacts_dir=str(tmp_path),
            reservation_id="reservation-1",
        )

    assert exc_info.value.code == 1
    assert order == ["write"]


def _lose_the_reservation_race(_event: object, **_kwargs: object) -> None:
    raise EpisodeAlreadyReserved({"incident_id": "other", "state": "launched"})


def test_losing_the_reservation_race_keeps_the_applied_asker_rank(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    write_stage_meta(artifacts)
    _patch_stage(monkeypatch, decision={})
    digests = iter(("applied", "recomputed"))
    monkeypatch.setattr(
        "sase.agent._escalation_stage_questions.escalation_decision",
        lambda _request: {
            "verdict": "escalate",
            "to_rung": "@xlarge",
            "concrete": "claude/opus@xhigh",
            "policy_digest": next(digests),
        },
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_questions.apply_incident_event",
        _lose_the_reservation_race,
    )

    boundary = stage_question_handoff(
        artifacts_dir=str(artifacts), questions=[{"question": "Pick one"}]
    )

    assert boundary.record["kind"] == "questions"
    assert boundary.record["payload"]["asker_rank"]["policy_digest"] == "applied"
