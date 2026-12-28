"""Queue, admission and the first prompt agree on a paced agent's model."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from sase.axe import _run_agent_runner_admission as admission
from sase.axe import run_agent_runner_launch as launch
from sase.axe.run_agent_phases import extract_directives_and_write_meta
from sase.axe.run_agent_runner_bootstrap import RunnerBootstrap
from sase.axe.run_agent_runner_state import RunnerRunState
from sase.llm_provider import config, provider_priority_routing, registry
from sase.llm_provider.launch_selection import launch_selection_from_reservation
from sase.llm_provider.provider_disable import disable_provider
from sase.llm_provider.temporary_override import set_alias_override
from sase.llm_provider.types import InvokeResult
from sase.llm_provider.usage import pacing
from sase.macro.directives import PromptDirectives
from sase.macro.models import create_anonymous_workflow
from sase.macro.workflow_executor import WorkflowExecutor
from sase.macro.workflow_executor_steps_prompt_launch import (
    resolve_prompt_step_launch_selection,
)
from tests.llm_provider._provider_config_helpers import mock_provider_config
from tests.llm_provider._usage_pacing_helpers import (
    NOW,
    READINGS,
    mock_pacing_inputs,
    usage_read,
)


def _configure(monkeypatch, enabled=True):
    mock_provider_config(
        monkeypatch,
        {
            "pacing": {"enabled": enabled, "prefer": ["claude", "codex", "agy"]},
            "default_model": "@medium",
        },
    )


@pytest.fixture(autouse=True)
def _offline(monkeypatch, tmp_path, real_model_alias_defaults):
    _configure(monkeypatch)
    mock_pacing_inputs(monkeypatch, tmp_path)
    monkeypatch.setattr(
        registry, "provider_routing_facts", pacing.provider_routing_facts
    )
    monkeypatch.delenv("SASE_LLM_EXEC_PROVIDER", raising=False)
    capture = provider_priority_routing.capture_provider_routing_context
    monkeypatch.setattr(
        provider_priority_routing,
        "capture_provider_routing_context",
        lambda now=None: capture(NOW),
    )
    monkeypatch.setattr(admission, "wait_for_runner_slot", Mock(return_value="start"))
    monkeypatch.setattr(admission, "bump_spawn_telemetry", Mock())
    yield
    config._get_model_aliases_for_token.cache_clear()


def _queue(tmp_path, prompt="do the work"):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir(exist_ok=True)
    info = extract_directives_and_write_meta(prompt, str(tmp_path), str(artifacts))
    state = RunnerRunState(
        cl_name="test",
        project_file="",
        prompt_file="",
        output_path=str(tmp_path / "output.log"),
        workflow_name="run",
        timestamp="261227_120000",
        update_target="",
        is_home_mode=True,
        workspace_dir=str(tmp_path),
        workspace_num=0,
        project_name="home",
        artifacts_timestamp="20261227120000",
        artifacts_dir=str(artifacts),
        prompt=prompt,
        agent_model=info.model,
        agent_llm_provider=info.llm_provider,
    )
    return state, RunnerBootstrap(info, dict(info.meta), None, False, False, False)


def _read(state, name="agent_meta.json"):
    return json.loads((Path(state.artifacts_dir) / name).read_text())


def _refresh(readings):
    pacing.provider_usage_state_path().write_text(json.dumps(readings))
    pacing.load_provider_usage.return_value = usage_read(readings)


def _admit(state, bootstrap):
    with patch.object(admission, "launch_agent_run") as run:
        admission._admit_and_launch(state, bootstrap)
        run.assert_called_once_with(state, bootstrap)
    return _read(state)


@pytest.mark.parametrize("prompt", ["do the work", "%model:@medium\ndo the work"])
def test_admission_picks_once_for_retry_marker_and_provider(tmp_path, prompt):
    state, bootstrap = _queue(tmp_path, prompt)
    preview = _read(state)
    assert preview["llm_provider"] == "codex"
    assert preview["model_alias_reservation"]["provisional"] is True
    assert "model_pacing" not in preview

    def claim(*args, **kwargs):
        _refresh({"claude": (95, 65)})
        return "start"

    # Stop at retry configuration, after the home marker and a subsequent
    # bootstrap metadata write. Exercise the real prompt step below.
    admission.wait_for_runner_slot.side_effect = claim
    with (
        patch.object(launch, "_prepare_workspace_and_repos"),
        patch.object(launch, "capture_sdd_base_sha", return_value="base"),
        patch.object(launch, "capture_launch_evidence"),
        patch.object(launch, "preload_post_gate_modules"),
        patch(
            "sase.axe.run_agent_exec.get_retry_config", side_effect=StopIteration
        ) as retry,
        patch("sase.axe.run_agent_exec._publish_predicted_chat_path"),
        patch("sase.axe.run_agent_exec._publish_root_timestamp"),
        pytest.raises(StopIteration),
    ):
        admission._admit_and_launch(state, bootstrap)
    retry.assert_called_once_with("claude")
    assert (
        admission.bump_spawn_telemetry.call_args.kwargs["agent_llm_provider"]
        == "claude"
    )
    assert (state.agent_llm_provider, state.agent_model) == ("claude", "opus")
    admitted = _read(state)
    assert admitted["sdd_base_sha"] == "base"
    assert admitted["model_alias_reservation"]["provisional"] is False
    decision = admitted["model_pacing"]
    assert decision == bootstrap.agent_meta["model_pacing"]
    assert decision["size"] == "medium"
    assert decision["reason"] == "stepped_up" and decision["sentence"]
    assert decision["pick"]["reading"]["room"] == pytest.approx(30)
    assert decision["runners_up"] and decision["generated_at"] == NOW

    # Readings switch back before the first prompt. Opus is outside the
    # medium pool, but the admitted provider is still available.
    _refresh(READINGS)
    with (
        patch("sase.llm_provider._invoke.get_provider") as get_provider,
        patch(
            "sase.llm_provider._invoke.invoke_with_instructions",
            return_value=InvokeResult(content="ok"),
        ) as invoke,
        patch("sase.llm_provider._invoke.postprocess_success"),
        patch(
            "sase.finalizers.run_finalizers",
            side_effect=lambda **kw: kw["invoke_result"],
        ),
        patch("sase.history.chat.save_chat_history", return_value="/tmp/chat.md"),
    ):
        executor = WorkflowExecutor(
            workflow=create_anonymous_workflow(prompt),
            args={},
            artifacts_dir=state.artifacts_dir,
        )
        assert executor.execute()
    assert get_provider.call_args.args[0] == "claude"
    assert invoke.call_args.kwargs["model_override"] == "opus"
    assert invoke.call_args.kwargs["options"].reasoning_effort == "high"
    root = _read(state)
    assert root["model_alias_reservation"]["redeemed"] is True
    assert root["model_pacing"] == decision
    for record in (
        bootstrap.agent_meta,
        root,
        _read(state, "running.json"),
        _read(state, "prompt_step_main.json"),
    ):
        assert (record["llm_provider"], record["model"]) == ("claude", "opus")
    assert not (Path.home() / ".sase" / "llm_lb.json").exists()


def test_reexec_preserves_preview_then_ordered_pick_and_explicit_effort(tmp_path):
    prompt = "%model:@xlarge %effort:low\ndo the work"
    state, _ = _queue(tmp_path, prompt)
    original = _read(state)["model_alias_reservation"]
    assert original["alias"] == "xlarge" and original["provisional"]
    disable_provider("claude", None, source="test", now=NOW)
    state, bootstrap = _queue(tmp_path, prompt)
    assert bootstrap.agent_meta["model_alias_reservation"] == original
    admitted = _admit(state, bootstrap)
    assert admitted["llm_provider"] == "codex"
    assert admitted["reasoning_effort"] == "low"
    assert admitted["model_pacing"]["size"] == "xlarge"
    _, resumed = _queue(tmp_path, prompt)
    for key in ("model_alias_reservation", "model_pacing"):
        assert resumed.agent_meta[key] == admitted[key]


def test_cancellation_at_slot_claim_skips_the_start_pick(tmp_path):
    state, bootstrap = _queue(tmp_path)
    _refresh({"claude": (95, 65)})
    with (
        patch.object(admission, "end_canceled_start", side_effect=[False, True]),
        patch.object(admission, "launch_agent_run") as run,
    ):
        admission._admit_and_launch(state, bootstrap)
    run.assert_not_called()
    admission.bump_spawn_telemetry.assert_not_called()
    assert _read(state)["model_alias_reservation"]["provisional"]
    assert state.agent_llm_provider == "codex"
    pacing.load_provider_usage.assert_called_once()


@pytest.mark.parametrize("alias", ["medium", "setting:default_model"])
def test_new_override_wins_while_queued(tmp_path, alias):
    state, bootstrap = _queue(tmp_path)
    set_alias_override(alias, "claude/personal", None, source="test")
    result = _admit(state, bootstrap)
    assert (state.agent_llm_provider, state.agent_model) == ("claude", "personal")
    assert "model_alias_reservation" not in result and "model_pacing" not in result
    assert result["model"] == "personal"
    if alias == "setting:default_model":
        assert "model_alias" not in result and "model_alias_trail" not in result
    selection = resolve_prompt_step_launch_selection(
        state.artifacts_dir, directives=PromptDirectives()
    )
    assert selection.model == "personal"


def test_invalidated_pick_is_not_redeemed_even_on_same_trail(tmp_path):
    state, bootstrap = _queue(tmp_path)
    admitted = _admit(state, bootstrap)
    reservation = admitted["model_alias_reservation"]
    for field, value in (
        ("alias", "small"),
        ("alias_trail", ["other", "medium"]),
        ("alias_origin", "directive"),
    ):
        assert (
            launch_selection_from_reservation(
                {**reservation, field: value}, directives=PromptDirectives()
            )
            is None
        )
    disable_provider("codex", None, source="test", now=NOW)
    assert (
        launch_selection_from_reservation(reservation, directives=PromptDirectives())
        is None
    )


def test_new_override_after_admission_invalidates_borrowed_pick(tmp_path):
    state, bootstrap = _queue(tmp_path)
    _admit(state, bootstrap)
    set_alias_override("medium", "claude/personal", None, source="test")
    selected = resolve_prompt_step_launch_selection(
        state.artifacts_dir, directives=PromptDirectives()
    )
    assert selected.model == "personal" and selected.pacing is None


def test_failed_admission_leaves_preview_for_fresh_prompt_resolution(tmp_path):
    state, bootstrap = _queue(tmp_path)
    original = _read(state)
    _refresh({"claude": (95, 65)})
    with patch.object(admission, "write_agent_meta", side_effect=OSError("disk")):
        assert _admit(state, bootstrap) == original
    assert bootstrap.agent_meta["model_alias_reservation"]["provisional"]
    assert state.agent_llm_provider == "codex"
    assert (
        launch_selection_from_reservation(
            original["model_alias_reservation"], directives=PromptDirectives()
        )
        is None
    )
    selected = resolve_prompt_step_launch_selection(
        state.artifacts_dir, directives=PromptDirectives()
    )
    assert selected.provider == "claude"
    recovered = _read(state)
    assert "model_alias_reservation" not in recovered
    assert recovered["model"] == "opus"
    assert recovered["model_pacing"] == selected.pacing


@pytest.mark.parametrize("enabled", [True, False])
def test_unpaced_rotation_consumes_once_at_queue_or_start(
    tmp_path, monkeypatch, enabled
):
    _configure(monkeypatch, enabled=enabled)
    state, bootstrap = _queue(tmp_path)
    cursor = Path.home() / ".sase" / "llm_lb.json"
    if enabled:
        assert not cursor.exists()
        _configure(monkeypatch, enabled=False)
    else:
        assert cursor.exists()
        pacing.load_provider_usage.assert_not_called()
    result = _admit(state, bootstrap)
    assert "model_pacing" not in result
    assert "provisional" not in result["model_alias_reservation"]
    assert result["model"] == "sonnet"
    selected = resolve_prompt_step_launch_selection(
        state.artifacts_dir, directives=PromptDirectives()
    )
    assert selected.model == "sonnet"
    assert json.loads(cursor.read_text())["entries"]["medium"]["cursor"] == 1
