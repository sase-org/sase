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
                "alias": "@xxlarge",
                "alias_trail": ["@xxlarge"],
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
                "alias": "@xxlarge",
                "alias_trail": ["@xxlarge"],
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


def _shipped_alias_candidates(*aliases: str) -> dict[str, list[str]]:
    from sase.llm_provider.load_balancing import (
        concatenated_selector_members,
        parse_model_alias_selector,
    )
    from sase.llm_provider.model_alias_policy import implicit_alias_targets

    out: dict[str, list[str]] = {}
    for alias in aliases:
        selector = parse_model_alias_selector(implicit_alias_targets()[alias])
        assert selector is not None, alias
        out[f"@{alias}"] = list(concatenated_selector_members(selector))
    return out


def test_luna_work_escalates_to_astra_on_large(
    real_model_alias_defaults: None,
) -> None:
    candidates = _shipped_alias_candidates("large", "xlarge")
    result = escalation_decision(
        {
            "schema_version": capability_rung_wire_schema_version(),
            "trigger": "tale_plan",
            "model_facts": {
                "provider": "codex",
                "model": "gpt-6-luna",
                "effort": "high",
                "alias": "@medium",
                "alias_trail": ["@medium"],
            },
            "alias_candidates": {
                "@medium": ["codex/gpt-6-luna@high"],
                **candidates,
            },
            "policy": {
                "floors": {"tale_plan": "@large"},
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

    assert result["verdict"] == "escalate"
    assert result["to_rung"] == "@large"
    assert result["concrete"].startswith("codex/gpt-6.3-astra")


def test_large_astra_xhigh_avoids_spurious_provider_switch(
    real_model_alias_defaults: None,
) -> None:
    candidates = _shipped_alias_candidates("large", "xlarge")
    for trigger, floor in (
        ("tale_plan", "@large"),
        ("epic_plan", "@large"),
        ("question", "@xlarge"),
        ("strand", "@xlarge"),
    ):
        result = escalation_decision(
            {
                "schema_version": capability_rung_wire_schema_version(),
                "trigger": trigger,  # type: ignore[typeddict-item]
                "model_facts": {
                    "provider": "codex",
                    "model": "gpt-6.3-astra",
                    "effort": "xhigh",
                    "alias": "@large",
                    "alias_trail": ["@large"],
                },
                "alias_candidates": candidates,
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
        assert result["verdict"] in {"proceed", "escalate"}, (trigger, result)
        if result["verdict"] == "escalate":
            assert result["concrete"].startswith("codex/gpt-6.3-astra"), result
            assert result.get("provider_switched") is False
        else:
            assert result.get("provider_switched") in {False, None}


def test_shipped_neon_xhigh_ranks_at_large_and_carbon_at_xlarge(
    real_model_alias_defaults: None,
) -> None:
    """Shipped Carbon fallback moves the Neon xhigh run down to `@large`."""
    candidates = _shipped_alias_candidates("large", "xlarge")
    assert "agy/gemini-4-neon-xhigh" in candidates["@large"]
    assert "agy/gemini-4-neon-xhigh" not in candidates["@xlarge"]
    assert "agy/gemini-4-carbon-high" in candidates["@xlarge"]

    neon_rank = capability_rank(
        {
            "schema_version": capability_rung_wire_schema_version(),
            "ladder": list(_LADDER),
            "model_facts": {
                "provider": "agy",
                "model": "gemini-4-neon-xhigh",
                "effort": None,
                "alias": "@xxl",
                "alias_trail": ["@xxl"],
            },
            "alias_candidates": candidates,
            "top_models": list(_TOP_MODELS),
        }
    )
    assert neon_rank["rung"] == "@large"
    assert neon_rank["index"] == 3

    carbon_rank = capability_rank(
        {
            "schema_version": capability_rung_wire_schema_version(),
            "ladder": list(_LADDER),
            "model_facts": {
                "provider": "agy",
                "model": "gemini-4-carbon-high",
                "effort": None,
                "alias": "@xxl",
                "alias_trail": ["@xxl"],
            },
            "alias_candidates": candidates,
            "top_models": list(_TOP_MODELS),
        }
    )
    assert carbon_rank["rung"] == "@xlarge"
    assert carbon_rank["index"] == 4


def test_grok46_medium_escalates_to_large_via_floor_alias_fallback(
    real_model_alias_defaults: None,
) -> None:
    candidates = _shipped_alias_candidates("medium", "large", "xlarge")
    result = escalation_decision(
        {
            "schema_version": capability_rung_wire_schema_version(),
            "trigger": "tale_plan",
            "model_facts": {
                "provider": "grok",
                "model": "grok-4.6",
                "effort": "xhigh",
                "alias": "@medium",
                "alias_trail": ["@medium"],
            },
            "alias_candidates": candidates,
            "policy": {
                "floors": {"tale_plan": "@large"},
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

    assert result["verdict"] == "escalate"
    assert result["from_rung"] == "@medium"
    assert result["to_rung"] == "@large"
    assert result["provider_switched"] is True
    assert result["concrete"] in candidates["@large"]
    assert not result["concrete"].startswith("grok/")
