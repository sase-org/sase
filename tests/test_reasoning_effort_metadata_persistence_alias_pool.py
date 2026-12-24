"""Reasoning-effort metadata persistence tests for alias pool reservations."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest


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
