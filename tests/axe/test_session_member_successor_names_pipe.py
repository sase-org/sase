"""Staged pipe successor naming tests for session members.

Split from ``tests.axe.test_session_member_successor_names``; the original module
re-exports these tests so its import path keeps working.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from tests.axe._session_member_successor_names_helpers import (
    PROJECT,
    member_ctx_and_state,
)

__all__ = [
    "test_member_named_pipe_attaches_to_its_session_root",
    "test_member_unnamed_pipe_allocates_the_next_session_number",
    "test_previewed_name_lost_before_adoption_is_numbered",
]


def _prepare_pipe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    name_token: str | None,
    taken: tuple[str, ...] = (),
    saved_suffixes: tuple[str, ...] = (),
) -> dict[str, Any]:
    from sase.axe.run_agent_exec_pipe_staged import prepare_staged_pipe_successor

    ctx, state = member_ctx_and_state(tmp_path, monkeypatch, taken=taken)
    state.saved_chat_paths = [(suffix, "/tmp/chat.md") for suffix in saved_suffixes]
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_staged.reserve_launch_timestamp_batch",
        lambda _count: ["20261215101010"],
    )
    monkeypatch.setattr(
        "sase.artifacts.launch_artifacts_dir",
        lambda _project, _timestamp: str(tmp_path / "successor"),
    )
    record = prepare_staged_pipe_successor(
        {
            "prompt": "continue the plan",
            "reason": "hand off",
            "model": None,
            "name_token": name_token,
            "fresh": False,
            "pipe_depth": 0,
        },
        ctx,
        state,
        staged_id="staged-member-pipe",
        provider_response="done",
    )
    return record["successor"]


def test_member_named_pipe_attaches_to_its_session_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    successor = _prepare_pipe(tmp_path, monkeypatch, name_token="plan1")

    assert successor["agent_name"] == "acme--plan1"
    assert successor["role_suffix"] == "--plan1"
    assert successor["workflow_name"] == "acme"
    assert successor["relationships"]["piped_from"] == "acme--code"
    assert successor["attach_plan"]["parent_base"] == "acme"
    assert successor["attach_plan"]["parent_name"] == "acme--plan"
    assert successor["attach_plan"]["agent_name"] == "acme--plan1"


@pytest.mark.parametrize("lost_to", ["another-agent", "this-loop"])
def test_previewed_name_lost_before_adoption_is_numbered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lost_to: str
) -> None:
    from sase.core.paths import sase_projects_dir
    from sase.main.pipe_handler import _preview_named_successor

    ctx, _state_before = member_ctx_and_state(tmp_path, monkeypatch)
    preview = _preview_named_successor(
        "review",
        meta=ctx.agent_meta,
        artifacts_dir=str(sase_projects_dir() / PROJECT / "artifacts"),
    )
    assert preview is not None
    assert (preview.name, preview.taken) == ("acme--review", None)

    successor = _prepare_pipe(
        tmp_path,
        monkeypatch,
        name_token="review",
        taken=(preview.name,) if lost_to == "another-agent" else (),
        saved_suffixes=("--review",) if lost_to == "this-loop" else (),
    )

    for saved in (successor, successor["attach_plan"]):
        assert saved["agent_name"] == "acme--review_2"
        assert saved["role_suffix"] == "--review_2"
        assert saved["agent_session_role"] == "review"
    assert successor["loop_state"]["current_role_suffix"] == "--review_2"


def test_member_unnamed_pipe_allocates_the_next_session_number(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    successor = _prepare_pipe(tmp_path, monkeypatch, name_token=None)

    assert re.fullmatch(r"acme--\d+", successor["agent_name"])
    assert successor["attach_plan"]["parent_base"] == "acme"
    assert successor["workflow_name"] == "acme"
