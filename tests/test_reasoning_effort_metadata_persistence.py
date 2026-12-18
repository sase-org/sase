"""Reasoning-effort metadata persistence tests."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest


def test_agent_meta_persists_explicit_effort(tmp_path: Path) -> None:
    """An explicit ``%effort`` directive lands in ``agent_meta.json``."""
    from sase.axe.run_agent_phases import extract_directives_and_write_meta

    workspace_dir = str(tmp_path / "workspace")
    artifacts_dir = str(tmp_path / "artifacts")
    os.makedirs(workspace_dir, exist_ok=True)
    os.makedirs(artifacts_dir, exist_ok=True)

    extract_directives_and_write_meta(
        prompt="%effort:xhigh\ndo the work",
        workspace_dir=workspace_dir,
        artifacts_dir=artifacts_dir,
    )

    meta = json.loads(
        (tmp_path / "artifacts" / "agent_meta.json").read_text(encoding="utf-8")
    )
    assert meta["reasoning_effort"] == "xhigh"


def test_agent_meta_records_default_alias_for_plain_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A no-%model launch records the configured launch-default alias provenance."""
    from sase.axe.run_agent_phases import extract_directives_and_write_meta
    from tests._model_alias_defaults_fixture import (
        frozen_selector_provider_model_effort,
    )

    # Pin the config default to "unset" so the test is independent of the
    # developer's ~/.config/sase/sase.yml (which Phase 6 sets to xhigh).
    monkeypatch.setattr("sase.llm_provider.config._get_default_effort", lambda: None)

    workspace_dir = str(tmp_path / "workspace")
    artifacts_dir = str(tmp_path / "artifacts")
    os.makedirs(workspace_dir, exist_ok=True)
    os.makedirs(artifacts_dir, exist_ok=True)

    extract_directives_and_write_meta(
        prompt="just a plain prompt",
        workspace_dir=workspace_dir,
        artifacts_dir=artifacts_dir,
    )

    meta = json.loads(
        (tmp_path / "artifacts" / "agent_meta.json").read_text(encoding="utf-8")
    )
    provider, model, effort = frozen_selector_provider_model_effort("large", 0)
    assert (meta["llm_provider"], meta["model"], meta["reasoning_effort"]) == (
        provider,
        model,
        effort,
    )
    assert meta["model_alias"] == "large"
    assert meta["model_alias_trail"] == ["large"]
    assert meta["model_alias_origin"] == "default_model"


def test_agent_meta_default_alias_effort_beats_config_default_effort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Alias-borne launch-default effort wins before ``default_effort``."""
    from sase.axe.run_agent_phases import extract_directives_and_write_meta
    from tests._model_alias_defaults_fixture import (
        frozen_selector_provider_model_effort,
    )

    monkeypatch.setattr("sase.llm_provider.config._get_default_effort", lambda: "low")

    workspace_dir = str(tmp_path / "workspace")
    artifacts_dir = str(tmp_path / "artifacts")
    os.makedirs(workspace_dir, exist_ok=True)
    os.makedirs(artifacts_dir, exist_ok=True)

    extract_directives_and_write_meta(
        prompt="plain prompt",
        workspace_dir=workspace_dir,
        artifacts_dir=artifacts_dir,
    )

    meta = json.loads(
        (tmp_path / "artifacts" / "agent_meta.json").read_text(encoding="utf-8")
    )
    provider, model, effort = frozen_selector_provider_model_effort("large", 0)
    assert (meta["llm_provider"], meta["model"], meta["reasoning_effort"]) == (
        provider,
        model,
        effort,
    )
    assert meta["model_alias"] == "large"


def test_agent_meta_records_model_alias_and_launch_override_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Alias launches store the typed alias while model follows overrides."""
    from sase.axe.run_agent_phases import extract_directives_and_write_meta
    from sase.llm_provider import config as llm_config

    config = {
        "provider": "claude",
        "model_aliases": {"builtin": {"medium": "claude/sonnet"}},
    }
    monkeypatch.setattr(llm_config, "get_llm_provider_config", lambda: config)
    monkeypatch.setattr(
        "sase.llm_provider._registry_resolution.get_llm_provider_config", lambda: config
    )
    llm_config._get_model_aliases_for_token.cache_clear()

    workspace_dir = str(tmp_path / "workspace")
    artifacts_dir = str(tmp_path / "artifacts")
    os.makedirs(workspace_dir, exist_ok=True)
    os.makedirs(artifacts_dir, exist_ok=True)

    extract_directives_and_write_meta(
        prompt="%m(@medium, medium=codex/gpt-5)\ndo the work",
        workspace_dir=workspace_dir,
        artifacts_dir=artifacts_dir,
    )

    meta = json.loads(
        (tmp_path / "artifacts" / "agent_meta.json").read_text(encoding="utf-8")
    )
    assert meta["model_alias"] == "medium"
    assert meta["model_alias_trail"] == ["medium"]
    assert meta["model_alias_origin"] == "directive"
    assert (meta["llm_provider"], meta["model"]) == ("codex", "gpt-5")


def test_agent_meta_omits_model_alias_for_concrete_model(
    tmp_path: Path,
) -> None:
    from sase.axe.run_agent_phases import extract_directives_and_write_meta

    workspace_dir = str(tmp_path / "workspace")
    artifacts_dir = str(tmp_path / "artifacts")
    os.makedirs(workspace_dir, exist_ok=True)
    os.makedirs(artifacts_dir, exist_ok=True)

    extract_directives_and_write_meta(
        prompt="%model:claude/opus\ndo the work",
        workspace_dir=workspace_dir,
        artifacts_dir=artifacts_dir,
    )

    meta = json.loads(
        (tmp_path / "artifacts" / "agent_meta.json").read_text(encoding="utf-8")
    )
    assert "model_alias" not in meta
    assert "model_alias_trail" not in meta
    assert "model_alias_reservation" not in meta
    assert meta["model_alias_origin"] == "none"


def test_agent_meta_reserves_alias_pool_and_resume_reuses_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The axe metadata lane reserves the pool once; a re-exec reuses it."""
    from sase.axe.run_agent_phases import extract_directives_and_write_meta
    from sase.llm_provider import config as llm_config

    monkeypatch.setattr(
        llm_config,
        "get_llm_provider_config",
        lambda: {
            "provider": "claude",
            "model_aliases": {
                "custom": {
                    "pool": {
                        "model": "claude/opus@medium | codex/gpt-5.5",
                        "description": "Test pool.",
                    }
                }
            },
        },
    )
    monkeypatch.setattr(
        "sase.llm_provider._registry_resolution.get_llm_provider_config",
        llm_config.get_llm_provider_config,
    )
    monkeypatch.setattr(
        llm_config, "_resolved_target_is_available", lambda _target: True
    )
    llm_config._get_model_aliases_for_token.cache_clear()

    workspace_dir = str(tmp_path / "workspace")
    first_artifacts = str(tmp_path / "first")
    second_artifacts = str(tmp_path / "second")
    os.makedirs(workspace_dir, exist_ok=True)
    os.makedirs(first_artifacts, exist_ok=True)
    os.makedirs(second_artifacts, exist_ok=True)

    prompt = "%model:@pool\ndo the work"
    extract_directives_and_write_meta(
        prompt=prompt,
        workspace_dir=workspace_dir,
        artifacts_dir=first_artifacts,
    )
    # Simulate the same runner re-executing after a wait/resume boundary.
    extract_directives_and_write_meta(
        prompt=prompt,
        workspace_dir=workspace_dir,
        artifacts_dir=first_artifacts,
    )
    first = json.loads(
        (Path(first_artifacts) / "agent_meta.json").read_text(encoding="utf-8")
    )
    assert (first["llm_provider"], first["model"], first["reasoning_effort"]) == (
        "claude",
        "opus",
        "medium",
    )
    assert first["model_alias"] == "pool"
    assert first["model_alias_trail"] == ["pool"]
    assert first["model_alias_origin"] == "directive"
    assert first["model_alias_reservation"] == {
        "alias": "pool",
        "target": "claude/opus",
        "effort": "medium",
        "alias_trail": ["pool"],
        "alias_origin": "directive",
        "redeemed": False,
    }

    # A second, independent launch reserves the next cursor position.
    extract_directives_and_write_meta(
        prompt=prompt,
        workspace_dir=workspace_dir,
        artifacts_dir=second_artifacts,
    )
    second = json.loads(
        (Path(second_artifacts) / "agent_meta.json").read_text(encoding="utf-8")
    )
    assert (second["llm_provider"], second["model"]) == ("codex", "gpt-5.5")
    assert "reasoning_effort" not in second
    assert second["model_alias"] == "pool"
    assert second["model_alias_trail"] == ["pool"]
    assert second["model_alias_origin"] == "directive"
    assert second["model_alias_reservation"] == {
        "alias": "pool",
        "target": "codex/gpt-5.5",
        "effort": None,
        "alias_trail": ["pool"],
        "alias_origin": "directive",
        "redeemed": False,
    }


def test_agent_meta_default_lane_reserves_pool_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The implicit default launch lane reserves a pool member at bootstrap."""
    from sase.axe.run_agent_phases import extract_directives_and_write_meta
    from sase.llm_provider import config as llm_config
    from sase.llm_provider.model_alias_policy import LARGE_MODEL_ALIAS_NAME
    from tests._model_alias_defaults_fixture import (
        frozen_selector_provider_model_effort,
    )

    config = {"provider": "claude"}
    monkeypatch.setattr(llm_config, "get_llm_provider_config", lambda: config)
    monkeypatch.setattr(
        "sase.llm_provider._registry_resolution.get_llm_provider_config", lambda: config
    )
    monkeypatch.setattr(
        llm_config,
        "_resolved_target_is_available",
        lambda _target: True,
    )
    llm_config._get_model_aliases_for_token.cache_clear()

    workspace_dir = str(tmp_path / "workspace")
    first_artifacts = str(tmp_path / "first")
    second_artifacts = str(tmp_path / "second")
    os.makedirs(workspace_dir, exist_ok=True)
    os.makedirs(first_artifacts, exist_ok=True)
    os.makedirs(second_artifacts, exist_ok=True)
    state_path = Path.home() / ".sase" / "llm_lb.json"

    def cursor() -> int:
        if not state_path.exists():
            return 0
        state = json.loads(state_path.read_text(encoding="utf-8"))
        return int(state["entries"][LARGE_MODEL_ALIAS_NAME]["cursor"])

    extract_directives_and_write_meta(
        prompt="do the work",
        workspace_dir=workspace_dir,
        artifacts_dir=first_artifacts,
    )
    first = json.loads(
        (Path(first_artifacts) / "agent_meta.json").read_text(encoding="utf-8")
    )
    first_provider, first_model, first_effort = frozen_selector_provider_model_effort(
        LARGE_MODEL_ALIAS_NAME, 0
    )
    assert (first["llm_provider"], first["model"], first["reasoning_effort"]) == (
        first_provider,
        first_model,
        first_effort,
    )
    assert first["model_alias"] == "large"
    assert first["model_alias_trail"] == ["large"]
    assert first["model_alias_origin"] == "default_model"
    assert first["model_alias_reservation"] == {
        "alias": LARGE_MODEL_ALIAS_NAME,
        "target": f"{first_provider}/{first_model}",
        "effort": first_effort,
        "alias_trail": ["large"],
        "alias_origin": "default_model",
        "redeemed": False,
    }
    assert cursor() == 1

    extract_directives_and_write_meta(
        prompt="do the work",
        workspace_dir=workspace_dir,
        artifacts_dir=first_artifacts,
    )
    preserved = json.loads(
        (Path(first_artifacts) / "agent_meta.json").read_text(encoding="utf-8")
    )
    assert preserved["model_alias"] == "large"
    assert preserved["model_alias_trail"] == ["large"]
    assert preserved["model_alias_origin"] == "default_model"
    assert (preserved["llm_provider"], preserved["model"]) == (
        first_provider,
        first_model,
    )
    assert preserved["model_alias_reservation"] == first["model_alias_reservation"]
    assert cursor() == 1

    # A second, independent launch reserves the next pool member.
    extract_directives_and_write_meta(
        prompt="do the work",
        workspace_dir=workspace_dir,
        artifacts_dir=second_artifacts,
    )
    second = json.loads(
        (Path(second_artifacts) / "agent_meta.json").read_text(encoding="utf-8")
    )
    second_provider, second_model, second_effort = (
        frozen_selector_provider_model_effort(LARGE_MODEL_ALIAS_NAME, 1)
    )
    assert (second["llm_provider"], second["model"], second["reasoning_effort"]) == (
        second_provider,
        second_model,
        second_effort,
    )
    assert second["model_alias"] == "large"
    assert second["model_alias_trail"] == ["large"]
    assert second["model_alias_origin"] == "default_model"
    assert second["model_alias_reservation"] == {
        "alias": LARGE_MODEL_ALIAS_NAME,
        "target": f"{second_provider}/{second_model}",
        "effort": second_effort,
        "alias_trail": ["large"],
        "alias_origin": "default_model",
        "redeemed": False,
    }
    assert cursor() == 0


def test_step_marker_persists_and_preserves_effort(tmp_path: Path) -> None:
    """The step marker stores ``reasoning_effort`` and preserves it on rewrite."""
    from sase.macro.workflow_executor import WorkflowExecutor
    from sase.macro.workflow_models import (
        StepState,
        StepStatus,
        Workflow,
        WorkflowStep,
    )

    step = WorkflowStep(name="s1", agent="do it")
    workflow = Workflow(name="wf", steps=[step])
    executor = WorkflowExecutor(workflow=workflow, args={}, artifacts_dir=str(tmp_path))

    state = StepState(name="s1", status=StepStatus.IN_PROGRESS)
    executor._save_prompt_step_marker(
        "s1",
        state,
        model="opus",
        llm_provider="claude",
        reasoning_effort="xhigh",
        model_alias="medium",
        model_alias_trail=["medium", "worker"],
        model_alias_origin="directive",
    )

    marker_path = tmp_path / "prompt_step_s1.json"
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    assert marker["reasoning_effort"] == "xhigh"
    assert marker["model_alias"] == "medium"
    assert marker["model_alias_trail"] == ["medium", "worker"]
    assert marker["model_alias_origin"] == "directive"

    # A later rewrite that does not re-pass the effort keeps the stored value
    # (mirrors model/llm_provider preservation).
    state.status = StepStatus.COMPLETED
    executor._save_prompt_step_marker("s1", state)
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    assert marker["reasoning_effort"] == "xhigh"
    assert marker["model_alias"] == "medium"
    assert marker["model_alias_trail"] == ["medium", "worker"]
    assert marker["model_alias_origin"] == "directive"


def test_agent_meta_omits_unhonored_default_effort_for_agy_concrete_and_pool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default effort is dropped from agent_meta and pool reservations for agy."""
    from sase.axe.run_agent_phases import extract_directives_and_write_meta
    from sase.llm_provider import config as llm_config

    config = {
        "provider": "claude",
        "default_effort": "xhigh",
        "model_aliases": {
            "custom": {
                "xlarge_test": {
                    "model": "agy/gemini-4-neon-xhigh | claude/opus",
                    "description": "Mixed agy + claude pool.",
                }
            }
        },
    }
    monkeypatch.setattr(llm_config, "get_llm_provider_config", lambda: config)
    monkeypatch.setattr(
        "sase.llm_provider._registry_resolution.get_llm_provider_config", lambda: config
    )
    monkeypatch.setattr(
        llm_config, "_resolved_target_is_available", lambda _target: True
    )
    monkeypatch.setattr(
        "sase.llm_provider.launch_selection.resolved_target_is_available",
        lambda _target, **_kwargs: True,
    )
    monkeypatch.setattr(llm_config, "_get_default_effort", lambda: "xhigh")
    llm_config._get_model_aliases_for_token.cache_clear()

    workspace_dir = str(tmp_path / "workspace")
    concrete_dir = str(tmp_path / "concrete")
    pool_agy_dir = str(tmp_path / "pool_agy")
    pool_claude_dir = str(tmp_path / "pool_claude")
    for directory in (workspace_dir, concrete_dir, pool_agy_dir, pool_claude_dir):
        os.makedirs(directory, exist_ok=True)

    extract_directives_and_write_meta(
        prompt="%model:agy/gemini-4-neon-xhigh\ndo the work",
        workspace_dir=workspace_dir,
        artifacts_dir=concrete_dir,
    )
    concrete_meta = json.loads(
        (Path(concrete_dir) / "agent_meta.json").read_text(encoding="utf-8")
    )
    assert (concrete_meta["llm_provider"], concrete_meta["model"]) == (
        "agy",
        "gemini-4-neon-xhigh",
    )
    assert "reasoning_effort" not in concrete_meta

    extract_directives_and_write_meta(
        prompt="%model:@xlarge_test\ndo the work",
        workspace_dir=workspace_dir,
        artifacts_dir=pool_agy_dir,
    )
    pool_agy_meta = json.loads(
        (Path(pool_agy_dir) / "agent_meta.json").read_text(encoding="utf-8")
    )
    assert (pool_agy_meta["llm_provider"], pool_agy_meta["model"]) == (
        "agy",
        "gemini-4-neon-xhigh",
    )
    assert "reasoning_effort" not in pool_agy_meta
    assert pool_agy_meta["model_alias_reservation"]["effort"] is None

    extract_directives_and_write_meta(
        prompt="%model:@xlarge_test\ndo the work",
        workspace_dir=workspace_dir,
        artifacts_dir=pool_claude_dir,
    )
    pool_claude_meta = json.loads(
        (Path(pool_claude_dir) / "agent_meta.json").read_text(encoding="utf-8")
    )
    assert (
        pool_claude_meta["llm_provider"],
        pool_claude_meta["model"],
        pool_claude_meta["reasoning_effort"],
    ) == ("claude", "opus", "xhigh")
    assert pool_claude_meta["model_alias_reservation"]["effort"] == "xhigh"


@pytest.mark.parametrize(
    "prompt",
    [
        "%model:agy/gemini-4-neon-xhigh@xhigh\ndo the work",
        "%model:agy/gemini-4-neon-xhigh %effort:xhigh\ndo the work",
    ],
)
def test_explicit_agy_effort_stays_explicit_and_fails_in_agy_invoke(
    prompt: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit unsupported effort on agy is preserved and rejected at invoke."""
    from sase.llm_provider.agy import AgyProvider
    from sase.llm_provider.launch_selection import resolve_launch_selection
    from sase.llm_provider.types import LLMInvocationError, LLMInvocationOptions
    from sase.macro.directives import extract_prompt_directives

    _, directives = extract_prompt_directives(prompt)
    selection = resolve_launch_selection(directives, consume=False)
    assert selection is not None
    assert selection.provider == "agy"
    assert selection.model == "gemini-4-neon-xhigh"
    assert selection.reasoning_effort == "xhigh"
    assert selection.effort_explicit is True

    monkeypatch.setattr(
        "sase.llm_provider._agy_invocation.resolve_agy_executable", lambda: "agy"
    )
    monkeypatch.setattr(
        "sase.llm_provider._agy_invocation.agy_supports_stream_json",
        lambda _bin: True,
    )
    with pytest.raises(LLMInvocationError, match="does not support reasoning-effort"):
        AgyProvider().invoke(
            "do the work",
            model_tier="large",
            suppress_output=True,
            model_override=selection.model,
            options=LLMInvocationOptions(
                reasoning_effort=selection.reasoning_effort,
                explicit=selection.effort_explicit,
            ),
        )


def test_reservation_redemption_sanitizes_prefix_agy_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pre-fix agy reservations on disk drop unhonored non-explicit effort."""
    from sase.llm_provider import config as llm_config
    from sase.llm_provider.launch_selection import launch_selection_from_reservation
    from sase.macro.directives import extract_prompt_directives

    config = {
        "provider": "claude",
        "default_effort": "xhigh",
        "model_aliases": {
            "custom": {
                "xlarge_test": {
                    "model": "agy/gemini-4-neon-xhigh | claude/opus",
                    "description": "Mixed pool.",
                }
            }
        },
    }
    monkeypatch.setattr(llm_config, "get_llm_provider_config", lambda: config)
    monkeypatch.setattr(
        "sase.llm_provider._registry_resolution.get_llm_provider_config", lambda: config
    )
    monkeypatch.setattr(
        llm_config, "_resolved_target_is_available", lambda _target: True
    )
    monkeypatch.setattr(
        "sase.llm_provider.launch_selection.resolved_target_is_available",
        lambda _target, **_kwargs: True,
    )
    monkeypatch.setattr(llm_config, "_get_default_effort", lambda: "xhigh")
    llm_config._get_model_aliases_for_token.cache_clear()

    pre_fix_reservation = {
        "alias": "xlarge_test",
        "target": "agy/gemini-4-neon-xhigh",
        "effort": "xhigh",
        "alias_trail": ["xlarge_test"],
        "alias_origin": "directive",
        "redeemed": False,
    }
    _, implicit_directives = extract_prompt_directives("%model:@xlarge_test\ndo work")
    redeemed = launch_selection_from_reservation(
        pre_fix_reservation, directives=implicit_directives
    )
    assert redeemed is not None
    assert redeemed.reasoning_effort is None
    assert redeemed.effort_explicit is False

    _, explicit_directives = extract_prompt_directives(
        "%model:@xlarge_test %effort:xhigh\ndo work"
    )
    explicit_redeemed = launch_selection_from_reservation(
        pre_fix_reservation, directives=explicit_directives
    )
    assert explicit_redeemed is not None
    assert explicit_redeemed.reasoning_effort == "xhigh"
    assert explicit_redeemed.effort_explicit is True


def test_runner_reexec_and_root_meta_reconcile_clear_prefix_agy_effort(
    tmp_path: Path,
) -> None:
    """Runner re-exec and root-meta reconciliation strip pre-fix agy effort."""
    from sase.axe.run_agent_phases import extract_directives_and_write_meta
    from sase.llm_provider.launch_selection import LaunchSelection
    from sase.macro.directives import PromptDirectives
    from sase.macro.workflow_executor_steps_prompt_launch import (
        _launch_selection_from_agent_meta,
        update_root_agent_meta_from_launch,
    )

    workspace_dir = str(tmp_path / "workspace")
    artifacts_dir = str(tmp_path / "artifacts")
    os.makedirs(workspace_dir, exist_ok=True)
    os.makedirs(artifacts_dir, exist_ok=True)
    meta_path = Path(artifacts_dir) / "agent_meta.json"
    meta_path.write_text(
        json.dumps(
            {
                "llm_provider": "agy",
                "model": "gemini-4-neon-xhigh",
                "reasoning_effort": "xhigh",
                "model_alias": "xlarge",
                "model_alias_trail": ["xlarge"],
                "model_alias_origin": "directive",
                "model_alias_reservation": {
                    "alias": "xlarge",
                    "target": "agy/gemini-4-neon-xhigh",
                    "effort": "xhigh",
                    "alias_trail": ["xlarge"],
                    "alias_origin": "directive",
                    "redeemed": False,
                },
            }
        ),
        encoding="utf-8",
    )

    # Inherited prompt-step selection ignores stale unhonored agy effort.
    inherited = _launch_selection_from_agent_meta(
        artifacts_dir, directives=PromptDirectives()
    )
    assert inherited is not None
    assert inherited.provider == "agy"
    assert inherited.model == "gemini-4-neon-xhigh"
    assert inherited.reasoning_effort is None
    assert inherited.effort_explicit is False

    # Re-exec via extract_directives_and_write_meta strips unhonored effort.
    extract_directives_and_write_meta(
        prompt="%model:agy/gemini-4-neon-xhigh\ndo the work",
        workspace_dir=workspace_dir,
        artifacts_dir=artifacts_dir,
    )
    reexec_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert "reasoning_effort" not in reexec_meta
    assert reexec_meta["model_alias_reservation"]["effort"] is None

    # Explicit directive on re-exec keeps reasoning_effort so invocation rejects it.
    meta_path.write_text(
        json.dumps(
            {
                "llm_provider": "agy",
                "model": "gemini-4-neon-xhigh",
                "reasoning_effort": "xhigh",
            }
        ),
        encoding="utf-8",
    )
    extract_directives_and_write_meta(
        prompt="%model:agy/gemini-4-neon-xhigh@xhigh\ndo the work",
        workspace_dir=workspace_dir,
        artifacts_dir=artifacts_dir,
    )
    explicit_reexec_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert explicit_reexec_meta["reasoning_effort"] == "xhigh"

    # update_root_agent_meta_from_launch removes stale reasoning_effort when None.
    update_root_agent_meta_from_launch(
        artifacts_dir,
        directives=PromptDirectives(model="agy/gemini-4-neon-xhigh"),
        launch_selection=LaunchSelection(
            provider="agy",
            model="gemini-4-neon-xhigh",
            reasoning_effort=None,
            effort_explicit=False,
        ),
    )
    reconciled = json.loads(meta_path.read_text(encoding="utf-8"))
    assert "reasoning_effort" not in reconciled


def test_step_marker_rewrite_clears_prefix_unhonored_agy_effort(tmp_path: Path) -> None:
    """Preserving a pre-fix agy step marker drops unhonored reasoning_effort."""
    from sase.macro.workflow_executor import WorkflowExecutor
    from sase.macro.workflow_models import (
        StepState,
        StepStatus,
        Workflow,
        WorkflowStep,
    )

    step = WorkflowStep(name="s1", agent="do it")
    workflow = Workflow(name="wf", steps=[step])
    executor = WorkflowExecutor(workflow=workflow, args={}, artifacts_dir=str(tmp_path))

    marker_path = tmp_path / "prompt_step_s1.json"
    marker_path.write_text(
        json.dumps(
            {
                "workflow_name": "wf",
                "step_name": "s1",
                "status": "in_progress",
                "model": "gemini-4-neon-xhigh",
                "llm_provider": "agy",
                "reasoning_effort": "xhigh",
            }
        ),
        encoding="utf-8",
    )

    state = StepState(name="s1", status=StepStatus.COMPLETED)
    executor._save_prompt_step_marker("s1", state)
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    assert marker["llm_provider"] == "agy"
    assert marker["model"] == "gemini-4-neon-xhigh"
    assert marker["reasoning_effort"] is None
