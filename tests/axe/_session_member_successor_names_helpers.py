"""Shared builders for session-member successor name tests.

Split from ``tests.axe.test_session_member_successor_names``. Not a conftest so
modules opt in by importing helpers directly; exported names are public so
split test modules never import ``_``-prefixed names across files.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.axe.run_agent_exec_types import AgentExecContext, LoopState
from tests._dynamic_agent_session_attach_helpers import artifact_record

PROJECT = "test_proj"
ROOT_TS = "20261215090000"
MEMBER_TS = "20261215091000"


def make_exec_ctx(
    tmp_path: Path, agent_name: str | None, **agent_meta: Any
) -> AgentExecContext:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    return AgentExecContext(
        cl_name="test",
        project_file=str(tmp_path / "project.sase"),
        workspace_dir=str(tmp_path),
        output_path=str(tmp_path / "output"),
        workspace_num=1,
        timestamp="20261215T090000",
        update_target="",
        project_name=PROJECT,
        is_home_mode=False,
        artifacts_dir=str(artifacts),
        artifacts_timestamp="20261215_090000",
        vcs_tag=None,
        agent_name=agent_name,
        agent_model="fakey-large",
        agent_llm_provider="fakey",
        agent_vcs_provider=None,
        agent_hidden=False,
        agent_meta=dict(agent_meta),
        local_macros={},
    )


def make_loop_state(artifacts_dir: Path, *, role_suffix: str = "") -> LoopState:
    return LoopState(
        current_prompt="prompt",
        current_role_suffix=role_suffix,
        current_artifacts_dir=str(artifacts_dir),
        loop_outcome="",
        sdd_spec_path=None,
        original_prompt="prompt",
    )


def _session_records() -> list[SimpleNamespace]:
    return [
        artifact_record(
            name="acme--plan",
            workflow_name="acme",
            agent_session="acme",
            role_suffix="--plan",
            timestamp=ROOT_TS,
            project_name=PROJECT,
        ),
        artifact_record(
            name="acme--code",
            workflow_name="acme",
            agent_session="acme",
            role_suffix="--code",
            parent_timestamp=ROOT_TS,
            timestamp=MEMBER_TS,
            project_name=PROJECT,
            has_done_marker=False,
        ),
    ]


def _patch_resolver_snapshot(
    monkeypatch: pytest.MonkeyPatch, records: list[SimpleNamespace]
) -> None:
    snapshot = SimpleNamespace(records=records)
    monkeypatch.setattr(
        "sase.agent._agent_session_attach_candidates.agent_session_snapshot",
        lambda _project_name: snapshot,
    )
    monkeypatch.setattr(
        "sase.agent._agent_session_attach_candidates.dismissed_identity_dicts",
        lambda: [],
    )
    monkeypatch.setattr("sase.agent.names.get_reserved_agent_names", lambda: set())


def member_ctx_and_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, taken: tuple[str, ...] = ()
) -> tuple[AgentExecContext, LoopState]:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    extra = [
        artifact_record(name=name, agent_session="acme", project_name=PROJECT)
        for name in taken
    ]
    _patch_resolver_snapshot(monkeypatch, [*_session_records(), *extra])
    member_meta = {
        "name": "acme--code",
        "workflow_name": "acme",
        "agent_session": "acme",
        "role_suffix": "--code",
        "parent_timestamp": ROOT_TS,
        "model": "fakey-large",
        "llm_provider": "fakey",
    }
    ctx = make_exec_ctx(tmp_path, "acme--code", **member_meta)
    origin = Path(ctx.artifacts_dir)
    (origin / "agent_meta.json").write_text(json.dumps(member_meta), encoding="utf-8")
    return ctx, make_loop_state(origin)
