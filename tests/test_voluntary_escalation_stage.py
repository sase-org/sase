"""Voluntary escalation staging: top-rung target, refusal, and pinned bypass."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sase.agent import escalation_stage, escalation_voluntary
from sase.agent.escalation_facts import gather_escalation_facts
from sase.agent.escalation_stage import ESCALATION_NAME_TOKEN
from sase.agent.escalation_voluntary import stage_voluntary_handoff


def _write_meta(artifacts: Path, **fields: object) -> None:
    payload = {
        "name": "sess--code",
        "agent_session": "sess",
        **fields,
    }
    (artifacts / "agent_meta.json").write_text(json.dumps(payload), encoding="utf-8")


def _patch_voluntary(
    monkeypatch: Any,
    *,
    decision: dict[str, object],
    reserved: dict[str, object] | None = None,
) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []

    class _Facts:
        policy = {"pipe_depth": 0, "ladder": ["@large", "@xlarge"], "top_models": []}
        model_facts: dict[str, object] = {}
        alias_candidates: dict[str, tuple[str, ...]] = {}

        def decision_request(self, trigger: str) -> dict[str, str]:
            return {"trigger": trigger}  # type: ignore[return-value]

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
        "sase.agent.escalation_voluntary.episode_key_for",
        lambda **kwargs: {
            "kind": "session_boundary",
            "session_id": kwargs["session_id"],
        },
    )
    monkeypatch.setattr(
        "sase.agent.escalation_voluntary.incident_for_episode", lambda _key: reserved
    )
    monkeypatch.setattr(
        "sase.agent.escalation_voluntary.session_incident_count", lambda _sid: 0
    )
    monkeypatch.setattr(
        "sase.agent.escalation_voluntary.apply_incident_event", fake_apply
    )
    monkeypatch.setattr(
        "sase.agent.escalation_voluntary.escalation_decision", lambda _req: decision
    )
    monkeypatch.setattr(
        "sase.agent.escalation_voluntary.asker_rank_fields",
        lambda _artifacts_dir, *_args, **_kwargs: {
            "rung": "@medium",
            "resolved_concrete": "claude/sonnet@high",
            "requested_alias": "@medium",
            "alias_trail": ["@medium"],
            "policy_digest": "v1",
            "pinned_exempt": False,
        },
    )
    monkeypatch.setattr(
        "sase.agent.escalation_voluntary.gather_escalation_facts",
        lambda *_args, **_kwargs: _Facts(),
    )
    return events


def test_voluntary_floor_is_the_ladder_top(tmp_path: Path, monkeypatch: Any) -> None:
    from sase.config.escalation import EscalationConfig, EscalationFloorsConfig

    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(artifacts)
    monkeypatch.setattr(
        "sase.agent.escalation_facts.build_alias_candidates", lambda _ladder: {}
    )
    monkeypatch.setattr(
        "sase.agent.escalation_facts.get_max_agent_pipe_chain", lambda: 8
    )
    monkeypatch.setattr(
        "sase.agent.escalation_facts.get_escalation_config",
        lambda: EscalationConfig(
            floors=EscalationFloorsConfig(
                question="@xlarge",
                tale_plan="@large",
                epic_plan="@large",
                strand="@xlarge",
            ),
            ladder=("@small", "@medium"),
        ),
    )
    facts = gather_escalation_facts(str(artifacts))
    assert list(facts.policy.get("ladder") or []) == ["@small", "@medium"]
    assert facts.policy["floors"]["voluntary"] == "@medium"


def test_voluntary_escalate_stages_pipe_with_reason(
    tmp_path: Any, monkeypatch: Any
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(artifacts)
    events = _patch_voluntary(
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
    decision = stage_voluntary_handoff(
        artifacts_dir=str(artifacts), reason="need a stronger model"
    )
    assert decision.outcome == "escalate"
    assert decision.record is not None
    assert decision.record["kind"] == "pipe"
    assert decision.record["payload"]["name_token"] == ESCALATION_NAME_TOKEN
    assert decision.record["payload"]["reason"] == "need a stronger model"
    assert "Voluntary escalation reason" in decision.record["payload"]["prompt"]
    assert "need a stronger model" in decision.record["payload"]["prompt"]
    assert events[0]["event"] == "reserve"
    assert events[0]["trigger"] == "voluntary"
    assert events[0]["payload"]["reason"] == "need a stronger model"
    assert "voluntary" in decision.message


def test_voluntary_escalate_carries_questions(tmp_path: Any, monkeypatch: Any) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(artifacts)
    events = _patch_voluntary(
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
    questions = [{"question": "Ship it?", "options": [{"label": "Yes"}]}]
    decision = stage_voluntary_handoff(
        artifacts_dir=str(artifacts),
        reason="need review",
        questions=questions,
    )
    assert decision.outcome == "escalate"
    assert decision.record is not None
    nested = decision.record["payload"]["escalation"]["payload"]
    assert nested["questions"] == questions
    assert nested["reason"] == "need review"
    assert events[0]["payload"]["questions"] == questions


def test_voluntary_escalate_carries_plan_draft(tmp_path: Any, monkeypatch: Any) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(artifacts)
    events = _patch_voluntary(
        monkeypatch,
        decision={
            "verdict": "escalate",
            "from_rung": "@large",
            "to_rung": "@xlarge",
            "concrete": "claude/opus@xhigh",
            "provider_switched": False,
            "policy_digest": "v1",
        },
    )
    draft = {"draft_path": "/tmp/plan.md", "tier": "tale", "bead_association": {}}
    decision = stage_voluntary_handoff(
        artifacts_dir=str(artifacts), reason="carry it up", plan_draft=draft
    )
    assert decision.outcome == "escalate"
    assert decision.record is not None
    nested = decision.record["payload"]["escalation"]["payload"]
    assert nested["plan_draft"] == draft
    assert events[0]["payload"]["plan_draft"] == draft


def test_voluntary_refuses_at_or_above_top_rung(
    tmp_path: Any, monkeypatch: Any
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(artifacts)
    _patch_voluntary(
        monkeypatch,
        decision={
            "verdict": "proceed",
            "from_rung": "@xlarge",
            "to_rung": "@xlarge",
            "reason": "at or above floor",
        },
    )
    decision = stage_voluntary_handoff(
        artifacts_dir=str(artifacts), reason="need a stronger model"
    )
    assert decision.outcome == "refuse"
    assert decision.record is None
    assert "/sase_questions" in decision.message


def test_voluntary_fail_open_records_unavailable(
    tmp_path: Any, monkeypatch: Any
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(artifacts)
    events = _patch_voluntary(
        monkeypatch,
        decision={
            "verdict": "fail_open",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "reason": "session escalation budget spent",
        },
    )
    decision = stage_voluntary_handoff(
        artifacts_dir=str(artifacts), reason="need a stronger model"
    )
    assert decision.outcome == "fail_open"
    assert decision.record is None
    assert decision.message.startswith("escalation unavailable:")
    assert events[0]["event"] == "fail_open"
    assert events[0]["trigger"] == "voluntary"


def test_voluntary_bypasses_pinned_exemption(tmp_path: Any, monkeypatch: Any) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(artifacts)
    seen: dict[str, Any] = {}

    class _PinnedFacts:
        policy = {"pipe_depth": 0, "ladder": ["@large", "@xlarge"], "top_models": []}
        model_facts: dict[str, object] = {}
        alias_candidates: dict[str, tuple[str, ...]] = {}

        def decision_request(self, trigger: str) -> dict[str, Any]:
            return {
                "trigger": trigger,
                "policy": dict(self.policy, pinned=True),
            }

    def fake_decision(request: dict[str, Any]) -> dict[str, Any]:
        seen[request.get("trigger")] = request.get("policy", {}).get("pinned")
        return {
            "verdict": "escalate",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "concrete": "claude/opus@xhigh",
            "provider_switched": False,
            "policy_digest": "v1",
        }

    monkeypatch.setattr(
        "sase.agent.escalation_voluntary.episode_key_for",
        lambda **kwargs: {
            "kind": "session_boundary",
            "session_id": kwargs["session_id"],
        },
    )
    monkeypatch.setattr(
        "sase.agent.escalation_voluntary.incident_for_episode", lambda _key: None
    )
    monkeypatch.setattr(
        "sase.agent.escalation_voluntary.session_incident_count", lambda _sid: 0
    )
    monkeypatch.setattr(
        "sase.agent.escalation_voluntary.apply_incident_event",
        lambda event, current=None: {"incident": {}, "replayed": False},
    )
    monkeypatch.setattr(
        "sase.agent.escalation_voluntary.escalation_decision", fake_decision
    )
    monkeypatch.setattr(
        "sase.agent.escalation_voluntary.asker_rank_fields",
        lambda _artifacts_dir, *_args, **_kwargs: {"rung": "@medium"},
    )
    monkeypatch.setattr(
        "sase.agent.escalation_voluntary.gather_escalation_facts",
        lambda *_args, **_kwargs: _PinnedFacts(),
    )
    decision = stage_voluntary_handoff(
        artifacts_dir=str(artifacts), reason="explicit ask"
    )
    assert decision.outcome == "escalate"
    assert seen["voluntary"] is False


def test_voluntary_requires_reason(tmp_path: Path) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(artifacts)
    decision = stage_voluntary_handoff(artifacts_dir=str(artifacts), reason="   ")
    assert decision.outcome == "fail_open"
    assert decision.record is None


def test_voluntary_reuses_reserved_pipe(tmp_path: Any, monkeypatch: Any) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(artifacts)
    reserved = {
        "incident_id": "inc-1",
        "state": "reserved",
        "staged_identity": "staged-1",
        "concrete": "claude/opus@xhigh",
        "to_rung": "@xlarge",
        "from_rung": "@medium",
        "provider_switched": False,
        "predecessor": "sess--code",
        "trigger": "voluntary",
        "payload": {"reason": "need a stronger model"},
    }
    _patch_voluntary(
        monkeypatch,
        decision={"verdict": "escalate"},
        reserved=reserved,
    )
    decision = stage_voluntary_handoff(
        artifacts_dir=str(artifacts), reason="need a stronger model"
    )
    assert decision.outcome == "escalate"
    assert decision.record is not None
    assert decision.record["staged_id"] == "staged-1"


def test_voluntary_prompt_states_takeover_and_consent(
    tmp_path: Any, monkeypatch: Any
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(artifacts)
    _patch_voluntary(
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
    decision = stage_voluntary_handoff(
        artifacts_dir=str(artifacts), reason="need a stronger model"
    )
    assert decision.record is not None
    prompt = decision.record["payload"]["prompt"]
    assert "Take over the work" in prompt
    assert "Consent boundary" in prompt


def test_escalation_voluntary_exports_stable_surface() -> None:
    assert "stage_voluntary_handoff" in escalation_voluntary.__all__
    assert "VoluntaryStagedDecision" in escalation_voluntary.__all__
    assert "stage_voluntary_handoff" not in escalation_stage.__all__
