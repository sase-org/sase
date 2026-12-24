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
