"""Builtin refresh-docs chop coverage."""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

from sase.axe.chop_proposals import prepare_chop_proposals, proposal_previews
from sase.axe.chop_script_context import ChopScriptContext, write_chop_context
from sase.chops.builtin import run_builtin_chop
from sase.macro.directives import extract_prompt_directives
from sase.scripts.sase_chop_refresh_docs import (
    DEFAULT_POLISH_PROMPT,
    DEFAULT_UPDATE_PROMPT,
)


@pytest.fixture(autouse=True)
def _isolate_chop_result_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep an outer chop runner or user config from leaking into tests."""

    monkeypatch.delenv("SASE_CHOP_RESULT_FILE", raising=False)
    monkeypatch.setattr("sase.config.load_merged_config", lambda: {})


def _run_refresh_docs(
    tmp_path: Path,
    *,
    target: dict[str, object] | None,
    vars: dict[str, object] | None = None,
) -> dict[str, object]:
    importlib.import_module("sase.scripts.sase_chop_refresh_docs")
    result_path = tmp_path / "result.json"
    context_path = tmp_path / "context.json"
    write_chop_context(
        ChopScriptContext(
            max_hook_runners=1,
            max_agent_runners=1,
            zombie_timeout_seconds=60,
            query="",
            lumberjack_name="docs",
            state_dir=str(tmp_path),
            all_patches_file=str(tmp_path / "all.json"),
            filtered_patches_file=str(tmp_path / "filtered.json"),
            result_file=str(result_path),
            target=target,
            vars=vars,
        ),
        str(context_path),
    )

    run_builtin_chop("refresh_docs", ["--context", str(context_path)])
    return json.loads(result_path.read_text(encoding="utf-8"))


def test_refresh_docs_emits_chained_update_and_polish_proposals(
    tmp_path: Path,
) -> None:
    result = _run_refresh_docs(
        tmp_path,
        target={
            "name": "sase-core",
            "project": "gh_sase-org__sase-core",
            "workspace": "gh:sase-org/sase-core",
        },
    )

    assert result["status"] == "ok"
    assert result["counters"] == {"proposals": 2, "targets": 1}
    proposals = result["proposed_launches"]
    assert isinstance(proposals, list)
    assert proposals[0]["id"] == "update"
    assert proposals[0]["workspace"] == "gh:sase-org/sase-core"
    assert "Refresh the documentation for sase-core" in proposals[0]["prompt"]
    assert proposals[1]["id"] == "polish"
    assert proposals[1]["wait_on"] == "update"
    assert "Verify every changed description" in proposals[1]["prompt"]

    prepared = prepare_chop_proposals(
        "refresh_docs",
        result,
        target_key="sase-core",
        run_id="20260719T072506_123456",
    )
    previews = proposal_previews(prepared)
    first_name = "chop.refresh_docs.sase-core.6_123456.1"
    assert previews[0]["agent_name"] == first_name
    assert previews[1]["agent_name"] == "chop.refresh_docs.sase-core.6_123456.2"
    assert previews[1]["wait_name"] == first_name
    assert f"%wait:{first_name}" in previews[1]["prompt"]
    assert "#!" not in previews[0]["prompt"]
    assert "#!" not in previews[1]["prompt"]


@pytest.mark.parametrize("prompt", [DEFAULT_UPDATE_PROMPT, DEFAULT_POLISH_PROMPT])
def test_refresh_docs_default_prompts_follow_documentation_contract(
    prompt: str,
) -> None:
    normalized_prompt = " ".join(prompt.lower().split())

    assert "documentation-contract constraints" in normalized_prompt
    assert "follow its page types, word budgets, and change-to-docs routing" in (
        normalized_prompt
    )
    assert "keep each page in its single mode" in normalized_prompt
    assert "propose a split instead of growing an over-budget page" in (
        normalized_prompt
    )
    assert "fix broken steps only" in normalized_prompt
    assert "never move pages between sections or tabs" in normalized_prompt
    assert "report code/docs disagreements in your final response" in (
        normalized_prompt
    )


@pytest.mark.parametrize("prompt", [DEFAULT_UPDATE_PROMPT, DEFAULT_POLISH_PROMPT])
def test_refresh_docs_default_prompts_enforce_docs_only_scope(prompt: str) -> None:
    normalized_prompt = " ".join(prompt.lower().split())

    assert (
        "must not create, modify, or delete source code, tests, build configuration, "
        "or any other non-documentation file"
    ) in normalized_prompt
    assert "even to fix a bug you are confident about" in normalized_prompt
    assert "document the actual current behavior" in normalized_prompt
    assert "describe it in your final response" in normalized_prompt
    assert "but do not fix it" in normalized_prompt
    assert "sidecar correction" not in normalized_prompt


def test_prepared_chop_runs_use_non_colliding_agent_names() -> None:
    result = {
        "proposed_launches": [
            {"prompt": "Update.", "workspace": "git:sase"},
            {"prompt": "Polish.", "workspace": "git:sase", "wait_on": 0},
        ]
    }

    first = prepare_chop_proposals(
        "refresh_docs",
        result,
        target_key="sase",
        run_id="20260719T072506_123456",
    )
    second = prepare_chop_proposals(
        "refresh_docs",
        result,
        target_key="sase",
        run_id="20260719T072507_654321",
    )

    assert {proposal.agent_name for proposal in first}.isdisjoint(
        proposal.agent_name for proposal in second
    )
    assert [proposal.agent_name for proposal in first] == [
        "chop.refresh_docs.sase.6_123456.1",
        "chop.refresh_docs.sase.6_123456.2",
    ]


def test_refresh_docs_accepts_prompt_overrides(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.core.runner_slots._queue_weight._role_config",
        lambda project: {"worker": {"weight": 4}},
    )
    result = _run_refresh_docs(
        tmp_path,
        target={"name": "sase", "workspace": "gh:sase-org/sase"},
        vars={
            "prompt": "Write the operator guide.",
            "polish_prompt": "Fact-check the operator guide.",
        },
    )

    proposals = result["proposed_launches"]
    assert isinstance(proposals, list)
    assert [proposal["prompt"] for proposal in proposals] == [
        "Write the operator guide.",
        "Fact-check the operator guide.",
    ]


def test_refresh_docs_weighs_default_prompts_like_coders(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.core.runner_slots._queue_weight._role_config",
        lambda project: {"worker": {"weight": 4}},
    )
    result = _run_refresh_docs(
        tmp_path,
        target={"name": "sase", "workspace": "gh:sase-org/sase"},
    )

    proposals = result["proposed_launches"]
    assert isinstance(proposals, list)
    assert [proposal["prompt"] for proposal in proposals] == [
        f"%queue(weight=4)\n{DEFAULT_UPDATE_PROMPT.format(project='sase').strip()}",
        f"%queue(weight=4)\n{DEFAULT_POLISH_PROMPT.format(project='sase').strip()}",
    ]

    prepared = prepare_chop_proposals(
        "refresh_docs",
        result,
        target_key="sase",
        run_id="20260719T072506_123456",
        lumberjack_wait_runners=20,
    )
    previews = proposal_previews(prepared)
    for preview in previews:
        prompt = preview["prompt"]
        assert "%queue(capacity=20)" in prompt
        assert "%queue(weight=4)" in prompt
        _, directives = extract_prompt_directives(prompt)
        assert directives.queue_capacity == 20
        assert directives.wait_runners == 20
        assert directives.queue_weight == 4.0


@pytest.mark.parametrize(
    "config",
    [
        {},
        {"worker": {"weight": None}, "planner": {"weight": 4}},
    ],
)
def test_refresh_docs_without_role_weights_keeps_default_prompts(
    tmp_path: Path,
    config: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.core.runner_slots._queue_weight._role_config", lambda project: config
    )
    result = _run_refresh_docs(
        tmp_path,
        target={"name": "sase", "workspace": "gh:sase-org/sase"},
    )

    proposals = result["proposed_launches"]
    assert isinstance(proposals, list)
    assert [proposal["prompt"] for proposal in proposals] == [
        DEFAULT_UPDATE_PROMPT.format(project="sase").strip(),
        DEFAULT_POLISH_PROMPT.format(project="sase").strip(),
    ]


def test_refresh_docs_fails_closed_without_target_workspace(tmp_path: Path) -> None:
    result = _run_refresh_docs(tmp_path, target={"name": "sase"})

    assert result["status"] == "check_error"
    assert result["reason"] == "missing_target_workspace"
    assert result["proposed_launches"] == []


def test_refresh_docs_fails_closed_for_invalid_prompt_override(
    tmp_path: Path,
) -> None:
    result = _run_refresh_docs(
        tmp_path,
        target={"name": "sase", "workspace": "gh:sase-org/sase"},
        vars={"prompt": ""},
    )

    assert result["status"] == "check_error"
    assert result["reason"] == "invalid_prompt_var"
    assert result["proposed_launches"] == []
