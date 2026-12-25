"""Staged and in-process successor identity and promotion tests.

Split from ``tests.axe.test_session_member_successor_names``; the original module
re-exports these tests so its import path keeps working.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.axe._session_member_successor_names_helpers import (
    make_exec_ctx,
    make_loop_state,
    member_ctx_and_state,
)

__all__ = [
    "test_in_process_member_check_composes_on_the_session",
    "test_member_final_done_name_composes_on_the_session",
    "test_member_inprocess_successor_promotes_with_the_session_name",
    "test_member_staged_successor_identity_composes_on_the_session",
    "test_promoting_a_member_with_its_session_name_is_a_no_op",
]


def test_member_staged_successor_identity_composes_on_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.staged_handoff import write_successor_prompt
    from sase.axe._run_agent_successor_shared import resolved_suffix
    from sase.axe.run_agent_successor_staged_identity import (
        build_staged_successor_identity,
    )
    from sase.axe.run_agent_successor_types import SuccessorRequest

    ctx, state = member_ctx_and_state(tmp_path, monkeypatch)
    request = SuccessorRequest(
        base_meta=dict(ctx.agent_meta),
        prompt="answered questions",
        suffix_template="--@",
    )
    suffix = resolved_suffix(ctx, request)

    identity = build_staged_successor_identity(
        ctx,
        state,
        request,
        staged_id="staged-member-questions",
        staged_kind="questions",
        suffix=suffix,
        timestamp="20261215101010",
        artifacts_dir=state.current_artifacts_dir,
        convert_timestamp=lambda value: value,
        launch_artifacts_dir=lambda _project, _ts: str(tmp_path / "successor"),
        write_successor_prompt=write_successor_prompt,
    )

    assert re.fullmatch(r"acme--\d+", identity["agent_name"])
    assert not identity["agent_name"].startswith("acme--code--")
    assert identity["workflow_name"] == "acme"
    assert identity["attach_plan"]["parent_base"] == "acme"


def test_member_inprocess_successor_promotes_with_the_session_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.axe.run_agent_successor_inprocess import (
        continue_as_inprocess_successor,
    )
    from sase.axe.run_agent_successor_types import SuccessorRequest

    ctx, state = member_ctx_and_state(tmp_path, monkeypatch)
    create = Mock(return_value=str(tmp_path / "successor"))
    promote = Mock()

    name = continue_as_inprocess_successor(
        ctx,
        state,
        SuccessorRequest(
            base_meta=dict(ctx.agent_meta),
            prompt="next",
            suffix="--plan1",
        ),
        create_artifacts=create,
        promote=promote,
        store_prompt=Mock(),
        write_model_meta=Mock(),
    )

    assert name == "acme--plan1"
    promote.assert_called_once_with(ctx.artifacts_dir, "acme")
    assert create.call_args.kwargs["agent_name_override"] == "acme--plan1"
    assert create.call_args.kwargs["workflow_name"] == "acme"


def test_promoting_a_member_with_its_session_name_is_a_no_op(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent._agent_session_promotion import promote_agent_to_agent_session

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    artifact_dir = tmp_path / "member"
    artifact_dir.mkdir()
    meta = {
        "name": "1mx--code",
        "workflow_name": "1mx",
        "agent_session": "1mx",
        "role_suffix": "--code",
    }
    meta_path = artifact_dir / "agent_meta.json"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    assert promote_agent_to_agent_session(artifact_dir, "1mx") == "1mx--code"

    persisted = json.loads(meta_path.read_text(encoding="utf-8"))
    assert persisted["name"] == "1mx--code"
    assert persisted["agent_session"] == "1mx"
    assert persisted["role_suffix"] == "--code"


def test_member_final_done_name_composes_on_the_session(tmp_path: Path) -> None:
    from sase.axe.run_agent_exec_finalize_chat import final_done_agent_name

    ctx = make_exec_ctx(tmp_path, "1mx--code", agent_session="1mx")
    state = make_loop_state(tmp_path, role_suffix="--plan1")
    state.agent_step = 2

    assert final_done_agent_name(ctx, state) == "1mx--plan1"
    state.agent_step = 1
    assert final_done_agent_name(ctx, state) == "1mx--code"


def test_in_process_member_check_composes_on_the_session(tmp_path: Path) -> None:
    from sase.axe.run_agent_exec_staged_adopters import _is_current_in_process_member

    ctx = make_exec_ctx(tmp_path, "1mx--code", agent_session="1mx")
    continuation = SimpleNamespace(
        ctx=ctx, state=make_loop_state(tmp_path, role_suffix="--plan1")
    )

    assert _is_current_in_process_member(
        continuation,  # type: ignore[arg-type]
        {"name": "1mx--plan1", "agent_session": "1mx"},
    )
    assert not _is_current_in_process_member(
        continuation,  # type: ignore[arg-type]
        {"name": "1mx--code--plan1", "agent_session": "1mx"},
    )
