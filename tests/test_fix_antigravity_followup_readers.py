"""Phase 3 regressions: unhonored effort never re-emitted by follow-up readers."""

from __future__ import annotations

import pytest

from sase.llm_provider import registry


@pytest.fixture
def _registry(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "providers": {
            "agy": {"supported_reasoning_efforts": []},
            "qwen": {"supported_reasoning_efforts": []},
            "codex": {
                "supported_reasoning_efforts": [
                    "none",
                    "minimal",
                    "low",
                    "medium",
                    "high",
                    "xhigh",
                ]
            },
            "claude": {
                "supported_reasoning_efforts": [
                    "low",
                    "medium",
                    "high",
                    "xhigh",
                    "max",
                ]
            },
            "opencode": {"supported_reasoning_efforts": ["low", "medium", "high"]},
            "legacy": {"supported_reasoning_efforts": None},
        },
        "model_to_provider": {
            "gemini-4-neon-xhigh": "agy",
            "gemini-4-hydrogen-high": "agy",
            "qwen3-max": "qwen",
        },
    }
    monkeypatch.setattr(
        "sase.llm_provider._registry_maps.cached_metadata_payload",
        lambda: payload,
    )


def test_inherited_route_filters_unhonored_agy_effort(_registry: None) -> None:
    from sase.monitor.outcome_policy import inherited_route_from_meta

    model, effort = inherited_route_from_meta(
        {
            "model": "gemini-4-neon-xhigh",
            "llm_provider": "agy",
            "reasoning_effort": "xhigh",
        }
    )
    assert model == "gemini-4-neon-xhigh"
    assert effort is None


def test_inherited_route_preserves_honored_claude_effort(_registry: None) -> None:
    from sase.monitor.outcome_policy import inherited_route_from_meta

    model, effort = inherited_route_from_meta(
        {"model": "opus", "llm_provider": "claude", "reasoning_effort": "high"}
    )
    assert (model, effort) == ("opus", "high")


def test_legacy_decision_filters_unhonored_effort(_registry: None) -> None:
    from sase.monitor.outcome_policy import settlement_policy_decision

    decision = settlement_policy_decision(
        "/nonexistent",
        {
            "monitor_next_action": "repair",
            "monitor_next_output": "tail",
            "model": "gemini-4-neon-xhigh",
            "llm_provider": "agy",
            "reasoning_effort": "xhigh",
        },
        "failed",
    )
    assert decision["effort"] is None


def test_apply_frozen_branch_heals_prefixed_inherited_effort(
    _registry: None, tmp_path
) -> None:
    import json

    from sase.monitor.outcome_policy import apply_frozen_branch

    tmp = tmp_path
    (tmp / "agent_meta.json").write_text(json.dumps({}), encoding="utf-8")
    meta: dict[str, object] = {
        "model": "gemini-4-neon-xhigh",
        "llm_provider": "agy",
        "reasoning_effort": "xhigh",
    }
    decision = {
        "model": "gemini-4-neon-xhigh",
        "effort": "xhigh",
        "branch": "failed",
        "outcome": "failed",
        "next_action": "repair",
    }
    frozen = {"explicit_policy": {"failed": {"action": "continue"}}}
    (tmp / "continuation_frozen_policy.json").write_text(
        json.dumps(frozen), encoding="utf-8"
    )
    # Seed the frozen policy inline so no file loader is required.
    meta["continuation_frozen_policy"] = frozen
    apply_frozen_branch(str(tmp), meta, decision)  # type: ignore[arg-type]
    assert meta["monitor_next_model"] == "gemini-4-neon-xhigh"


def test_followup_model_preserves_explicit_monitor_next_model_effort(
    _registry: None,
) -> None:
    from sase.monitor.outcome_policy import _followup_model

    decision = {"model": "gemini-4-neon-xhigh", "effort": "xhigh"}
    meta = {
        "model": "gemini-4-neon-xhigh",
        "llm_provider": "agy",
        "monitor_next_model": "agy/gemini-4-neon-xhigh@xhigh",
    }
    assert (
        _followup_model(decision, meta=meta, frozen={"explicit_policy": {}})
        == "gemini-4-neon-xhigh@xhigh"
    )


def test_followup_model_heals_cross_provider_inherited_effort(
    _registry: None,
) -> None:
    from sase.monitor.outcome_policy import _followup_model

    decision = {"model": "agy/gemini-4-hydrogen-high", "effort": "xhigh"}
    meta = {"model": "opus", "llm_provider": "claude", "reasoning_effort": "xhigh"}
    assert (
        _followup_model(decision, meta=meta, frozen={"explicit_policy": {}})
        == "agy/gemini-4-hydrogen-high"
    )


def test_turn_routing_prefix_filters_unhonored_effort(_registry: None) -> None:
    from sase.turns.prompt import turn_routing_prefix

    assert "%effort" not in turn_routing_prefix(None, "gemini-4-neon-xhigh", "xhigh")
    assert "%effort" not in turn_routing_prefix(
        None, "agy/gemini-4-neon-xhigh", "xhigh"
    )
    assert "%effort" not in turn_routing_prefix(None, "codex/gpt-6.3-astra", "max")
    preserved = turn_routing_prefix(None, "claude/opus", "high")
    assert "%effort:high" in preserved
    unknown = turn_routing_prefix(None, "test-model-xyz", "high")
    assert "%effort:high" in unknown
    explicit = turn_routing_prefix(
        None, "gemini-4-neon-xhigh", "xhigh", next_model="@small"
    )
    assert "%effort" not in explicit
    assert "%model:@small" in explicit


def test_gate_base_prompt_kwargs_filters_unhonored_effort(
    _registry: None, tmp_path
) -> None:
    from sase.gate_turn.followup import _base_prompt_kwargs
    from sase.gate_turn.followup_policy import GateFollowupPolicy

    artifacts = str(tmp_path)
    meta = {
        "model": "gemini-4-neon-xhigh",
        "llm_provider": "agy",
        "reasoning_effort": "xhigh",
    }
    policy = GateFollowupPolicy(
        branch_key="b",
        prompt="do it",
        output=("tail",),
        fork="none",
        model=None,
    )
    kwargs = _base_prompt_kwargs(
        artifacts,
        meta,  # type: ignore[arg-type]
        gate_state="answered",
        policy=policy,
        envelope={},
        response={"source": "cli"},
        reason=None,
    )
    assert kwargs["reasoning_effort"] is None


def test_hijack_concrete_targets_drop_unhonored_effort(_registry: None) -> None:
    from sase.agent.hijack._preview_values import concrete_model_target
    from sase.agent.hijack.recover_common import predecessor_concrete_target

    record = {
        "provider": "agy",
        "model": "gemini-4-neon-xhigh",
        "effort": "xhigh",
    }
    assert predecessor_concrete_target(record) == "agy/gemini-4-neon-xhigh"
    assert concrete_model_target(record) == "agy/gemini-4-neon-xhigh"


def test_hijack_preview_helpers_drop_unhonored_effort(_registry: None) -> None:
    from sase.agent.hijack._preview_recovery import (
        _model_display,
        _model_facts_for_preview,
    )

    record = {
        "provider": "agy",
        "model": "gemini-4-neon-xhigh",
        "effort": "xhigh",
    }
    facts = _model_facts_for_preview(record, None)
    assert facts["effort"] is None
    assert "@xhigh" not in _model_display(record)


def test_hijack_header_and_completion_drop_unhonored_effort(
    _registry: None,
) -> None:
    from sase.ace.tui.actions.agents._hijack_recovery_panel_impl import (
        _header_from_record,
    )
    from sase.ace.tui._agent_completion_candidates import _model_label

    record = {
        "provider": "agy",
        "model": "gemini-4-neon-xhigh",
        "effort": "xhigh",
    }
    assert "@xhigh" not in _header_from_record(record).plain

    class _Agent:
        llm_provider = "agy"
        model = "gemini-4-neon-xhigh"
        reasoning_effort = "xhigh"

    assert "@xhigh" not in (_model_label(_Agent()) or "")

    class _Honored:
        llm_provider = "claude"
        model = "opus"
        reasoning_effort = "high"

    assert "@high" in (_model_label(_Honored()) or "")


def test_escalation_facts_drop_unhonored_effort(_registry: None, tmp_path) -> None:
    import json

    from sase.agent.escalation_facts import gather_escalation_facts

    root = tmp_path
    (root / "agent_meta.json").write_text(
        json.dumps(
            {
                "llm_provider": "agy",
                "model": "gemini-4-neon-xhigh",
                "reasoning_effort": "xhigh",
            }
        ),
        encoding="utf-8",
    )
    facts = gather_escalation_facts(root)
    assert facts.model_facts["effort"] is None


def test_alias_history_drops_unhonored_effort(_registry: None) -> None:
    from sase.llm_provider.alias_history import _run_from_wire

    class _Wire:
        artifact_dir = "a"
        project_name = "p"
        workflow_dir_name = "w"
        timestamp = "t"
        alias_position = 0
        status = "done"
        has_done_marker = True
        hidden = False
        model_alias_origin = "direct"
        model_alias_trail: tuple[str, ...] = ()
        workflow_status = None
        agent_name = "agent"
        workflow_name = "wf"
        model = "gemini-4-neon-xhigh"
        llm_provider = "agy"
        reasoning_effort = "xhigh"
        model_alias = "xlarge"
        model_alias_origin = "direct"
        retry_attempt = 0
        bead_id = None
        cl_name = None
        workspace_num = 1
        prompt_snippet = ""
        used_macros: tuple[object, ...] = ()
        started_at = None
        finished_at = None

    run = _run_from_wire(_Wire(), snapshot=None)  # type: ignore[arg-type]
    assert run.reasoning_effort is None


def test_restart_directive_drops_unhonored_effort(_registry: None) -> None:
    from sase.ace.tui.models.artifact_files import _restart_model_directive

    class _Agent:
        model = "gemini-4-neon-xhigh"
        llm_provider = "agy"
        reasoning_effort = "xhigh"

    assert "@xhigh" not in _restart_model_directive(_Agent())  # type: ignore[arg-type]


def test_monitor_followup_prompt_omits_unhonored_effort(_registry: None) -> None:
    from sase.monitor.followup_prompt import compose_followup_prompt
    from tests.monitor._followup_prompt_fixtures import _COMMON

    prompt = compose_followup_prompt(
        starter_name="acme--0",
        monitor_state="completed",
        exit_code=0,
        elapsed_seconds=1.0,
        timeout_seconds=0.0,
        model="gemini-4-neon-xhigh",
        reasoning_effort=None,
        **_COMMON,
    )
    assert "%effort" not in prompt

    # Honored effort still renders.
    honored = compose_followup_prompt(
        starter_name="acme--0",
        monitor_state="completed",
        exit_code=0,
        elapsed_seconds=1.0,
        timeout_seconds=0.0,
        model="claude-sonnet-5",
        reasoning_effort="high",
        **_COMMON,
    )
    assert "%effort:high" in honored
    assert registry.honoured_reasoning_effort("agy", "xhigh") is None
