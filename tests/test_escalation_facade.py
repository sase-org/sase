"""Python facade round-trip to the core escalation decision binding."""

from __future__ import annotations

from sase.core.escalation_facade import escalation_decision


def test_escalation_decision_binding_round_trip() -> None:
    ladder = ["@xsmall", "@small", "@medium", "@large", "@xlarge"]
    result = escalation_decision(
        {
            "schema_version": 1,
            "trigger": "question",
            "model_facts": {
                "provider": "claude",
                "model": "sonnet",
                "effort": "high",
                "alias_trail": ["@medium"],
            },
            "alias_candidates": {
                "@xsmall": [],
                "@small": [],
                "@medium": ["claude/sonnet@high"],
                "@large": ["claude/opus@high"],
                "@xlarge": ["claude/opus@xhigh"],
            },
            "policy": {
                "floors": {"question": "@xlarge"},
                "ladder": ladder,
                "top_models": [],
                "respect_pinned_models": True,
                "pinned": False,
                "pipe_depth": 0,
                "pipe_chain_cap": 8,
                "incidents_used": 0,
                "max_incidents_per_session": 1,
                "cross_provider": "floor_alias_fallback",
            },
        }
    )

    assert result["schema_version"] == 1
    assert result["verdict"] == "escalate"
    assert result["from_rung"] == "@medium"
    assert result["to_rung"] == "@xlarge"
    assert result["concrete"] == "claude/opus@xhigh"
    assert result["provider_switched"] is False
    assert result["resolved_concrete"] == "claude/sonnet@high"
