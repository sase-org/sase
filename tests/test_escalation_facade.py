"""Python facade round-trip to the core escalation decision binding."""

from __future__ import annotations

import pytest

from sase.core.escalation_facade import (
    capability_rank,
    capability_rung_wire_schema_version,
    escalation_decision,
)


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


_LADDER = ["@xsmall", "@small", "@medium", "@large", "@xlarge"]
_TOP_MODELS = ("claude/claude-fable-*", "agy/gemini-4-carbon-high")


def _rank(provider: str, model: str) -> dict:
    return capability_rank(
        {
            "schema_version": capability_rung_wire_schema_version(),
            "ladder": list(_LADDER),
            "model_facts": {
                "provider": provider,
                "model": model,
                "effort": None,
                "alias": "@xxl",
                "alias_trail": ["@xxl"],
            },
            "alias_candidates": {},
            "top_models": list(_TOP_MODELS),
        }
    )


@pytest.mark.parametrize(
    "provider,model",
    [
        ("agy", "gemini-4-carbon-high"),
        ("claude", "claude-fable-5"),
    ],
)
def test_top_models_rank_at_xlarge_unpinned(provider: str, model: str) -> None:
    result = _rank(provider, model)

    assert result["rung"] == "@xlarge"
    assert result["index"] == len(_LADDER) - 1


@pytest.mark.parametrize(
    "model",
    ["gemini-4-carbon-medium", "gemini-4-carbon-low"],
)
def test_carbon_medium_low_receive_no_top_exemption(model: str) -> None:
    result = _rank("agy", model)

    assert result["rung"] is None
    assert result["index"] is None


@pytest.mark.parametrize(
    "trigger,floor",
    [
        ("question", "@xlarge"),
        ("tale_plan", "@large"),
        ("epic_plan", "@large"),
        ("strand", "@xlarge"),
    ],
)
@pytest.mark.parametrize(
    "provider,model",
    [
        ("agy", "gemini-4-carbon-high"),
        ("claude", "claude-fable-5"),
    ],
)
def test_top_models_proceed_without_downgrade(
    trigger: str, floor: str, provider: str, model: str
) -> None:
    result = escalation_decision(
        {
            "schema_version": capability_rung_wire_schema_version(),
            "trigger": trigger,  # type: ignore[typeddict-item]
            "model_facts": {
                "provider": provider,
                "model": model,
                "effort": None,
                "alias": "@xxl",
                "alias_trail": ["@xxl"],
            },
            "alias_candidates": {"@xlarge": [f"{provider}/{model}"]},
            "policy": {
                "floors": {trigger: floor},
                "ladder": list(_LADDER),
                "top_models": list(_TOP_MODELS),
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

    assert result["verdict"] == "proceed"
