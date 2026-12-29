"""A piped prompt reaches its successor as literal text."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.axe._run_agent_exec_pipe_shared import build_pipe_successor_prompt
from sase.llm_provider.preprocessing import (
    PreprocessResult,
    preprocess_prompt_early,
    preprocess_prompt_late,
)
from sase.macro._parsing import iter_macro_references
from sase.macro._literal_zones import literal_zone_ranges
from tests._project_fanout_helpers import patch_fanout_catalog
from tests.axe._session_member_successor_names_helpers import member_ctx_and_state

_SYNTAX = "#fork:x #gh:x %model:x $(touch ran) @file.md +sase {{ x }}"


def _early(prompt: str) -> PreprocessResult:
    return preprocess_prompt_early(prompt, context={"x": "RENDERED"})


def _live_refs(prompt: str) -> list[str]:
    literal = literal_zone_ranges(prompt)
    return [
        ref.raw
        for ref in iter_macro_references(prompt)
        if not any(start <= ref.start < end for start, end in literal)
    ]


@pytest.fixture(autouse=True)
def _workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setenv("SASE_PROMPT_AUTHORSHIP", "human")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "file.md").write_text("inlined", encoding="utf-8")
    patch_fanout_catalog(monkeypatch)


@pytest.mark.parametrize(
    "text",
    [
        f"Do it.\n{_SYNTAX}",
        f"%macros_enabled:true\n{_SYNTAX}",
        f"Pasted %macros_enabled:true {_SYNTAX}\n%xprompts_enabled:true\n{_SYNTAX}",
    ],
    ids=["plain", "pasted-marker", "pasted-markers"],
)
def test_syntax_in_piped_text_stays_inert(tmp_path: Path, text: str) -> None:
    early = _early(
        build_pipe_successor_prompt(
            text, parent_name="parent", fresh=False, model_prefix="%model:opus"
        )
    )

    assert early.directives.model == "opus"
    assert _live_refs(early.prompt) == ["#fork:parent"]
    delivered = preprocess_prompt_late(early.prompt)
    assert delivered.count(_SYNTAX) == text.count(_SYNTAX)
    assert not (tmp_path / "ran").exists()


@pytest.mark.parametrize("fence", ["```", "~~~~", "  ```", "```py"])
def test_an_unfinished_fence_cannot_wake_the_text_above_it(fence: str) -> None:
    text = f"Show {{{{ x }}}}\n%auto:off\n{fence}\ncode"
    early = _early(build_pipe_successor_prompt(text, parent_name="parent", fresh=False))

    assert early.directives.auto_present is False
    assert _live_refs(early.prompt) == ["#fork:parent"]
    delivered = preprocess_prompt_late(early.prompt)
    assert text in delivered
    assert "macros_enabled" not in delivered


def test_both_successor_prompts_are_literal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The recovery launch names the model that the in-process prompt inherits."""
    from sase.axe.run_agent_exec_pipe_staged import prepare_staged_pipe_successor

    ctx, state = member_ctx_and_state(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_staged.reserve_launch_timestamp_batch",
        lambda _count: ["20261215101010"],
    )
    monkeypatch.setattr(
        "sase.artifacts.launch_artifacts_dir",
        lambda _project, _timestamp: str(tmp_path / "successor"),
    )
    text = f"Do it.\n{_SYNTAX}"
    successor = prepare_staged_pipe_successor(
        {"prompt": text, "fresh": False, "pipe_depth": 0},
        ctx,
        state,
        staged_id="staged-literal-pipe",
        provider_response="done",
    )["successor"]

    in_process = Path(successor["prompt_ref"]).read_text(encoding="utf-8")
    recovery = Path(successor["launch_prompt_ref"]).read_text(encoding="utf-8")
    assert in_process != recovery
    for prompt in (in_process, recovery):
        early = _early(prompt)
        assert _live_refs(early.prompt) == ["#fork:acme--code"]
        assert text in early.prompt
