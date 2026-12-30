"""Shared fixture and builder for the ``test_held_approval_recovery*`` modules.

Not a conftest, so files opt in by importing ``held_approval_project`` (the
``project`` fixture) directly. It needs the ``tmp_home`` fixture from
``tests._agent_auto_restart_healer_helpers`` in the same test module.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.agent._staged_handoff_approval import ensure_staged_approval_context_locked
from sase.agent.staged_handoff import (
    STAGED_HANDOFF_FILENAME,
    build_plan_staged_record,
    build_questions_staged_record,
)
from sase.axe.run_agent_exec_staged import StagedInlineContinuation
from sase.axe.run_agent_exec_types import AgentExecContext, LoopState
from sase.core.paths import sase_projects_dir
from sase.main.qa_markdown import QARound
from tests._held_handoff_helpers import (
    STAGED_ID,
    held_origin,
    read_json,
    settle_finalizers,
    write_json,
)

PLAN = """---
tier: tale
title: Test plan
goal: Restore an interrupted review
size: small
---
# Review
Keep the original conversation.
"""
NAME = "example--review"
ROOT = "20261226141500"


@pytest.fixture(name="project")
def held_approval_project(
    tmp_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Isolate SASE state and return the held turn's project directory."""
    monkeypatch.setenv("SASE_HOME", str(tmp_home))
    monkeypatch.setenv("HOME", str(tmp_home))
    for key in (
        "SASE_AGENT_ROOT_TIMESTAMP",
        "SASE_AGENT_PROJECT_FILE",
        "SASE_AGENT_CL_NAME",
        "SASE_AGENT_TIMESTAMP",
        "SASE_ARTIFACTS_DIR",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    store = tmp_home / "plans-store"
    store.mkdir()
    monkeypatch.setattr(
        "sase.bead.store_locator.canonical_plans_dir_for_project",
        lambda project: store if project == "proj" else None,
    )
    monkeypatch.setattr(
        "sase.main.plan_approve_handler.send_desktop_notification", lambda *args: None
    )
    settle_finalizers(monkeypatch)
    return sase_projects_dir() / "proj"


def hold_approval(project: Path, kind: str = "plan", number: int = 0) -> Path:
    """Create a failed turn whose *kind* approval was staged but never adopted."""
    from sase.core.agent_artifact_paths import canonical_agent_artifact_path

    legacy = held_origin(project, kind="pipe")
    origin = canonical_agent_artifact_path("proj", "ace-run", legacy.name)
    origin.parent.mkdir(exist_ok=True, parents=True)
    legacy.rename(origin)
    workspace = project / "workspace"
    workspace.mkdir()
    project_file = project / "proj.sase"
    project_file.write_text(f"WORKSPACE_DIR: {workspace}\n")
    meta = read_json(origin / "agent_meta.json")
    meta.update(
        name=NAME,
        agent_session="example",
        role_suffix="--review",
        workspace_num=number,
        project_file=str(project_file),
        cl_name="work",
        auto_approve_argument="tale",
        launch_bead_id="proj-1",
    )
    write_json(origin / "agent_meta.json", meta)
    root = project / "artifacts" / "ace-run" / ROOT
    write_json(root / "agent_meta.json", {**meta, "name": "example--plan"})
    ctx = AgentExecContext(
        cl_name="work",
        project_file=str(project_file),
        workspace_dir=str(workspace),
        workspace_num=number,
        output_path=str(root / "output.log"),
        timestamp=ROOT,
        update_target="",
        project_name="proj",
        is_home_mode=False,
        artifacts_dir=str(root),
        artifacts_timestamp=ROOT,
        vcs_tag=None,
        agent_name="example",
        agent_model="test",
        agent_llm_provider="test",
        agent_vcs_provider=None,
        agent_hidden=False,
        agent_meta=meta,
        local_macros={},
    )
    state = LoopState(
        current_prompt="Review my changes",
        original_prompt="Build this",
        current_role_suffix="--review",
        current_artifacts_dir=str(origin),
        loop_outcome="failed",
        sdd_spec_path=None,
        question_base_prompt="Initial question",
    )
    state.qa_rounds = [
        QARound(questions=[{"question": "First?"}], answers=[{"selected": ["Yes"]}])
    ]
    if kind == "plan":
        archive = project / "202612" / "saved.md"
        archive.parent.mkdir()
        archive.write_text(PLAN)
        stage = build_plan_staged_record(
            plan_file=str(archive),
            original_file=str(archive),
            staged_id=STAGED_ID,
            extra_payload={
                "asker_rank": {"policy_digest": "test-rank", "rung": "review"}
            },
            dirty_obligations_at_stage=[],
        )
    else:
        stage = build_questions_staged_record(
            questions=[
                {
                    "question": "Which database?",
                    "options": [{"label": "SQLite"}, {"label": "PostgreSQL"}],
                }
            ],
            staged_id=STAGED_ID,
            extra_payload={
                "asker_rank": {"policy_digest": "test-rank", "rung": "review"}
            },
            dirty_obligations_at_stage=[],
        )
    write_json(origin / STAGED_HANDOFF_FILENAME, stage)
    ensure_staged_approval_context_locked(
        stage,
        artifacts_dir=str(origin),
        run_metadata=meta,
        continuation=StagedInlineContinuation(ctx=ctx, state=state),
    )
    return origin
