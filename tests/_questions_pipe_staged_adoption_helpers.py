"""Shared setup helpers for staged questions and pipe adoption tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase.agent._agent_session_attach_types import AgentSessionAttachLaunchPlan
from sase.agent.staged_handoff import (
    build_pipe_staged_record,
    write_staged_handoff,
    write_staged_handoff_response,
)
from sase.axe.run_agent_exec_staged import StagedInlineContinuation
from tests.staged_handoff_acceptance_helpers import PLANNER_RESPONSE
from tests.test_staged_custody_adoption import make_custody_continuation

PROVIDER_RESPONSE = PLANNER_RESPONSE


def stage_pipe(
    artifacts: Path,
    *,
    prompt: str = "finish the review",
    name_token: str | None = None,
) -> dict[str, Any]:
    record = build_pipe_staged_record(
        payload={
            "prompt": prompt,
            "reason": "hand off",
            "model": None,
            "name_token": name_token,
            "fresh": False,
            "pipe_depth": 0,
        },
        dirty_obligations_at_stage=[],
        created_at="2020-01-01T00:00:00Z",
    )
    write_staged_handoff(record, artifacts_dir=str(artifacts))
    write_staged_handoff_response(
        str(record["staged_id"]), PROVIDER_RESPONSE, artifacts_dir=str(artifacts)
    )
    return record


def overwrite_payload(
    artifacts: Path, record: dict[str, Any], payload: dict[str, Any]
) -> None:
    record["payload"] = payload
    (artifacts / ".sase_handoff_staged.json").write_text(
        json.dumps(record), encoding="utf-8"
    )


def patch_pipe_successor_setup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    artifacts: Path,
    *,
    parent_name: str = "agent",
) -> tuple[Path, list[str]]:
    successor = tmp_path / "pipe-successor"
    created: list[str] = []
    plan = AgentSessionAttachLaunchPlan(
        parent_arg=parent_name,
        suffix_arg="--1",
        parent_name=parent_name,
        parent_base=parent_name,
        parent_timestamp="20261028120000",
        parent_artifacts_dir=str(artifacts),
        role_suffix="--1",
        agent_name=f"{parent_name}--1",
        agent_session_role="feedback",
        parent_agent_session_member_name=parent_name,
        parent_agent_session_role_suffix="--0",
        parent_needs_rename=False,
        parent_project_name="sase",
        parent_cl_name="test-cl",
        parent_workspace_dir=str(tmp_path),
        parent_workspace_num=1,
    )

    def create(*_args: object, **kwargs: Any) -> str:
        created.append(str(successor))
        successor.mkdir(exist_ok=True)
        relationships = kwargs["relationships"]
        (successor / "agent_meta.json").write_text(
            json.dumps(
                {
                    "name": kwargs["agent_name_override"],
                    "staged_handoff_id": relationships["staged_handoff_id"],
                    "staged_successor_launch_id": relationships[
                        "staged_successor_launch_id"
                    ],
                }
            ),
            encoding="utf-8",
        )
        return str(successor)

    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_staged.allocate_agent_session_child_suffix",
        lambda *_args, **_kwargs: "--1",
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_staged.reserve_launch_timestamp_batch",
        lambda _count: ["20261031010101"],
    )
    monkeypatch.setattr(
        "sase.artifacts.launch_artifacts_dir", lambda *_args: str(successor)
    )
    monkeypatch.setattr(
        "sase.agent._agent_session_attach_resolution.resolve_agent_session_attach_plan",
        lambda *_args, **_kwargs: plan,
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_handoff.create_followup_artifacts", create
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_handoff.promote_to_workflow",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_handoff._store_followup_prompt_artifact",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_handoff.save_chat_history",
        lambda **_kwargs: "/fake/pipe-chat",
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_handoff.update_meta_field", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_handoff.update_step_marker_chat_path",
        lambda *_a, **_k: None,
    )
    return successor, created


def continuation_from_custody(
    tmp_path: Path, artifacts: Path
) -> StagedInlineContinuation:
    contexts = list(tmp_path.glob("runner-context-*"))
    context_root = tmp_path / f"runner-context-{len(contexts)}"
    context_root.mkdir()
    return make_custody_continuation(context_root, artifacts)
