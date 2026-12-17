"""An approved epic phase's ``expect_commit: false`` reaches its launch stamp."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sase.axe.commit_expectation_stamp import (
    MODE_OPTIONAL,
    MODE_REQUIRED,
    SASE_COMMIT_EXPECTATION_ENV,
    SOURCE_WORK_PHASE_BEAD,
    CommitExpectationRequest,
    _decode_commit_expectation_request,
)
from sase.bead.cli_work_handler import launch_epic_bead_work
from sase.bead.epic_from_plan import create_and_launch_epic_from_plan
from sase.bead.project import BeadProject

from .cli_work_helpers import FakeLaunchResult

PLAN_REF = "plan:202612/rollout.md"

OPTED_OUT_PLAN = """---
tier: epic
title: Rollout with a verify-only phase
goal: Ship the rollout and verify it
phases:
  - id: core
    title: Build the core
    depends_on: []
    description: "core: implement the shared core."
    size: small
  - id: verify
    title: Verify the rollout
    depends_on: [core]
    description: "verify: run the smoke suite; it only checks state."
    size: xsmall
    expect_commit: false
  - id: smoke
    title: Exercise the rollout
    depends_on: [core]
    size: xsmall
    expect_commit: false
  - id: planning
    title: Plan the broader follow-up
    depends_on: [core]
    description: "planning: propose the larger implementation as a tale."
    size: large
---
# Plan

Execute the rollout.
"""


def _write_plan_update(path: Path, content: str, _message: str) -> bool:
    path.write_text(content, encoding="utf-8")
    return True


def _launch_segments(
    project_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[bool], list[dict[str, str]]]:
    from sase.agent.names import AgentNameWipeResult

    plan_path = project_dir / "rollout.md"
    plan_path.write_text(OPTED_OUT_PLAN, encoding="utf-8")
    segments: list[dict[str, str]] = []
    monkeypatch.setattr(
        "sase.agent.names.wipe_agent_name_for_reuse",
        lambda name: AgentNameWipeResult(target_name=name, found=False),
    )

    def fake_launch(
        query: str,
        extra_env: object = None,
        segment_extra_env: Any = None,
        origin: object = None,
    ) -> FakeLaunchResult:
        del query, extra_env, origin
        segments.extend(dict(env) for env in segment_extra_env or ())
        return FakeLaunchResult()

    monkeypatch.setattr("sase.agent.launcher.launch_agent_from_cwd", fake_launch)
    monkeypatch.setattr(
        "sase.bead.sync.commit_epic_graph_checkpoint",
        lambda *_args, **_kwargs: False,
    )
    with BeadProject(project_dir) as proj:
        result = create_and_launch_epic_from_plan(
            proj,
            plan_path=plan_path,
            plan_ref=PLAN_REF,
            commit_plan_update=_write_plan_update,
            launch_work=lambda project, epic_id: launch_epic_bead_work(
                project, epic_id, dry_run=False, yes=True, no_push=True
            ),
        )
        persisted = [proj.show(phase.id).expect_commit for phase in result.phases]
    return persisted, segments


def _request(env: dict[str, str]) -> CommitExpectationRequest | None:
    return _decode_commit_expectation_request(env.get(SASE_COMMIT_EXPECTATION_ENV))


def test_opted_out_phases_persist_and_launch_optional(
    project_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    persisted, segments = _launch_segments(project_dir, monkeypatch)

    assert persisted == [True, False, False, True]
    requests = [_request(env) for env in segments]
    assert requests == [
        CommitExpectationRequest(source=SOURCE_WORK_PHASE_BEAD, mode=MODE_REQUIRED),
        CommitExpectationRequest(source=f"{PLAN_REF}#verify", mode=MODE_OPTIONAL),
        # A description-less phase gets the generated pointer naming its ID.
        CommitExpectationRequest(source=f"{PLAN_REF}#smoke", mode=MODE_OPTIONAL),
        None,  # planning phases wait for a proposed tale or child epic
        None,  # the land agent is never stamped
    ]
