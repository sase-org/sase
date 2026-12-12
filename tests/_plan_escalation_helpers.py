"""Shared monkeypatch helpers for the plan escalation tests."""

from __future__ import annotations

import pytest

ESCALATE_DECISION = {
    "verdict": "escalate",
    "from_rung": "@medium",
    "to_rung": "@large",
    "concrete": "claude/opus@xhigh",
    "provider_switched": False,
    "policy_digest": "v1",
}


def patch_plan_stage_core(
    monkeypatch: pytest.MonkeyPatch,
    *,
    decision: dict[str, object],
    reserved: dict[str, object] | None = None,
) -> list[dict[str, object]]:
    """Fake the plan stage's core decision and ledger; return the recorded events."""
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
        "sase.agent._escalation_stage_plans.episode_key_for",
        lambda **kwargs: {
            "kind": "session_boundary",
            "session_id": kwargs["session_id"],
        },
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_plans.incident_for_episode", lambda _key: reserved
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_plans.session_incident_count", lambda _sid: 0
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_plans.apply_incident_event", fake_apply
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_plans.escalation_decision", lambda _req: decision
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
        "sase.agent._escalation_stage_plans.gather_escalation_facts",
        lambda *_args, **_kwargs: _Facts(),
    )
    return events
