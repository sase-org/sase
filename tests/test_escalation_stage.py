"""Stage-time question escalation conversion and adoption fallback."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from dataclasses import replace

from sase.agent.escalation_adopt import (
    _questions_payload_for_fallback,
    read_escalation_fallback,
)
from sase.agent._escalation_publish_fallback import (
    _write_escalation_fallback,
)
from sase.agent.escalation_prompt import build_escalation_successor_prompt
from sase.agent.escalation_stage import (
    ESCALATION_NAME_TOKEN,
    StagedBoundary,
    forward_escalation_incident,
    maybe_resolve_escalation_incident,
    stage_question_handoff,
)
from sase.agent.staged_handoff import (
    STAGED_HANDOFF_FILENAME,
    build_questions_staged_record,
)
from sase.axe.run_agent_exec import LoopState
from sase.axe.run_agent_exec_staged import StagedInlineContinuation
from sase.axe.run_agent_exec_staged_adopters import _adopt_pipe
from tests._axe_run_agent_exec_helpers import make_exec_ctx


def _write_meta(artifacts: Path, **fields: object) -> None:
    payload = {
        "name": "sess--code",
        "agent_session": "sess",
        **fields,
    }
    (artifacts / "agent_meta.json").write_text(json.dumps(payload), encoding="utf-8")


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
    _write_meta(artifacts)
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
    _write_meta(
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
    _write_meta(artifacts)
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
    _write_meta(artifacts)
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
    _write_meta(artifacts)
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


def test_maybe_resolve_skips_when_questions_staged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(artifacts)
    record = build_questions_staged_record(questions=[{"question": "Pick one"}])
    (artifacts / STAGED_HANDOFF_FILENAME).write_text(
        json.dumps(record),
        encoding="utf-8",
    )
    called: list[str] = []
    monkeypatch.setattr(
        "sase.agent._escalation_stage_lifecycle.apply_incident_event",
        lambda *a, **k: called.append("apply"),
    )
    maybe_resolve_escalation_incident(str(artifacts))
    assert called == []


def test_maybe_resolve_launched_incident(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(
        artifacts,
        escalation_lineage={
            "incident_id": "inc-1",
            "trigger": "question",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "predecessor": "sess--code",
        },
    )
    launched = {
        "incident_id": "inc-1",
        "state": "launched",
        "episode_key": {"kind": "session_boundary", "session_id": "sess"},
    }
    events: list[dict[str, object]] = []
    monkeypatch.setattr(
        "sase.agent._escalation_stage_lifecycle.incident_by_id", lambda _iid: launched
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_lifecycle.apply_incident_event",
        lambda event, current=None: (
            events.append(dict(event)) or {"incident": launched}
        ),
    )
    maybe_resolve_escalation_incident(str(artifacts))
    assert events[0]["event"] == "resolve"
    assert events[0]["incident_id"] == "inc-1"


def test_maybe_resolve_does_not_guess_from_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(artifacts)
    events: list[dict[str, object]] = []
    monkeypatch.setattr(
        "sase.agent._escalation_stage_lifecycle.incident_by_id",
        lambda _iid: pytest.fail("resolution must use explicit escalation lineage"),
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_lifecycle.apply_incident_event",
        lambda event, current=None: events.append(dict(event)),
    )

    maybe_resolve_escalation_incident(str(artifacts))

    assert events == []


def test_maybe_resolve_leaves_strand_outcomes_to_reconciliation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(
        artifacts,
        escalation_lineage={
            "incident_id": "strand-1",
            "trigger": "strand",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "predecessor": "sess--code",
        },
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_lifecycle.incident_by_id",
        lambda _iid: {
            "incident_id": "strand-1",
            "trigger": "strand",
            "state": "launched",
        },
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_lifecycle.apply_incident_event",
        lambda *_a, **_k: pytest.fail("strand state is settled by the chop"),
    )

    maybe_resolve_escalation_incident(str(artifacts))


def test_fallback_payload_marks_escalation_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.agent.escalation_adopt.fail_incident", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "sase.agent.escalation_adopt.incident_by_id",
        lambda _iid: {"incident_id": "inc-1", "state": "reserved"},
    )
    payload = {
        "prompt": "take over",
        "escalation": {
            "incident_id": "inc-1",
            "trigger": "question",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "predecessor": "sess--code",
            "payload": {
                "questions": [{"question": "Pick one"}],
                "asker_rank": {
                    "trigger": "question",
                    "budget_used": 1,
                    "pipe_depth": 2,
                    "policy_digest": "reserved-digest",
                },
            },
        },
    }
    result = _questions_payload_for_fallback(payload, "provider gone")
    assert result is not None
    assert result["questions"][0]["question"] == "Pick one"
    assert result["asker_rank"]["policy_digest"] == "reserved-digest"
    assert result["escalation_unavailable"] == "escalation failed: provider gone"


def test_adopt_pipe_falls_back_to_questions_on_launch_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "origin"
    artifacts.mkdir()
    _write_meta(artifacts)
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "sase-home"))
    captured: dict[str, Any] = {}

    def fake_questions_marker(q_data, ctx, state, **kwargs):
        captured["q_data"] = q_data
        state.question_gate_artifacts_dir = str(tmp_path / "gate")
        return None

    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe.handle_staged_pipe_marker",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("provider gone")),
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_questions.handle_staged_questions_marker",
        fake_questions_marker,
    )
    monkeypatch.setattr(
        "sase.agent.escalation_adopt.fail_incident", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "sase.agent.escalation_adopt.incident_by_id",
        lambda _iid: {"incident_id": "inc-1", "state": "reserved"},
    )
    ctx = replace(
        make_exec_ctx(tmp_path, is_home_mode=False),
        artifacts_dir=str(artifacts),
        agent_name="sess",
    )
    state = LoopState(
        current_prompt="p",
        current_role_suffix="--code",
        current_artifacts_dir=str(artifacts),
        loop_outcome="completed",
        sdd_spec_path=None,
        original_prompt="p",
    )
    continuation = StagedInlineContinuation(ctx=ctx, state=state)
    staged_record = {
        "staged_id": "stage-1",
        "kind": "pipe",
        "payload": {
            "prompt": "take over",
            "escalation": {
                "incident_id": "inc-1",
                "trigger": "question",
                "from_rung": "@medium",
                "to_rung": "@xlarge",
                "predecessor": "sess--code",
                "payload": {
                    "questions": [{"question": "Pick one"}],
                    "asker_rank": {
                        "trigger": "question",
                        "budget_used": 1,
                        "pipe_depth": 2,
                        "policy_digest": "reserved-digest",
                    },
                },
            },
        },
    }
    outcome = _adopt_pipe(
        staged_record,
        {"name": "sess--code", "agent_session": "sess"},
        continuation,
        "reply",
    )
    assert captured["q_data"]["escalation_unavailable"].startswith("escalation failed:")
    assert captured["q_data"]["questions"][0]["question"] == "Pick one"
    assert captured["q_data"]["asker_rank"]["policy_digest"] == "reserved-digest"
    assert read_escalation_fallback(str(artifacts), "stage-1") is not None
    assert outcome.refs["escalation_fallback"] is True
    assert "successor_artifacts_dir" not in outcome.refs


def test_post_launch_error_records_launch_without_publishing_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "origin"
    artifacts.mkdir()
    _write_meta(artifacts)
    child = tmp_path / "successor"
    child.mkdir()
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "sase-home"))
    ctx = replace(
        make_exec_ctx(tmp_path, is_home_mode=False),
        artifacts_dir=str(artifacts),
        agent_name="sess",
    )
    state = LoopState(
        current_prompt="p",
        current_role_suffix="--code",
        current_artifacts_dir=str(artifacts),
        loop_outcome="completed",
        sdd_spec_path=None,
        original_prompt="p",
    )
    continuation = StagedInlineContinuation(ctx=ctx, state=state)
    staged_record = {
        "staged_id": "stage-launched",
        "kind": "pipe",
        "payload": {
            "prompt": "take over",
            "escalation": {
                "incident_id": "inc-launched",
                "trigger": "question",
                "from_rung": "@medium",
                "to_rung": "@xlarge",
                "predecessor": "sess--code",
                "payload": {"questions": [{"question": "Pick one"}]},
            },
        },
    }
    persisted: list[dict[str, Any]] = []

    def fail_after_launch(_payload, _ctx, loop_state, **_kwargs):
        loop_state.current_artifacts_dir = str(child)
        raise RuntimeError("provider failed after launch")

    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe.handle_staged_pipe_marker", fail_after_launch
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_adopters.read_staged_successor",
        lambda *_args, **_kwargs: {
            "delivery_state": "created",
            "successor": {
                "artifacts_dir": str(child),
                "agent_name": "sess--esc",
                "launch_identity": "stage-launched:child",
                "prompt_ref": "/tmp/prompt.md",
            },
        },
    )
    monkeypatch.setattr(
        "sase.agent.escalation_adopt.persist_pipe_escalation_launch",
        lambda payload, **kwargs: persisted.append({"payload": payload, **kwargs}),
    )
    monkeypatch.setattr(
        "sase.agent.escalation_adopt.adopt_escalation_questions_fallback",
        lambda *_args, **_kwargs: pytest.fail("must not publish after launch"),
    )

    outcome = _adopt_pipe(
        staged_record,
        {"name": "sess--code", "agent_session": "sess"},
        continuation,
        "reply",
    )

    assert outcome.custodian == str(child)
    assert persisted and persisted[0]["staged_id"] == "stage-launched"
    assert outcome.refs["successor_launch_identity"] == "stage-launched:child"


def test_write_and_read_escalation_fallback(tmp_path: Path) -> None:
    _write_escalation_fallback(
        str(tmp_path),
        staged_id="stage-1",
        questions=[{"question": "Pick one"}],
        reason="provider gone",
        gate_artifacts_dir="/tmp/gate",
    )
    marker = read_escalation_fallback(str(tmp_path), "stage-1")
    assert marker is not None
    assert marker["reason"] == "provider gone"
    assert read_escalation_fallback(str(tmp_path), "other") is None
