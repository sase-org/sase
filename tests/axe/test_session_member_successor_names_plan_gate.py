"""Plan-gate context and follow-up rebuild tests for session members.

Split from ``tests.axe.test_session_member_successor_names``; the original module
re-exports these tests so its import path keeps working.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase.axe.run_agent_exec_names import exec_session_name, exec_turn_name
from tests.axe._session_member_successor_names_helpers import (
    PROJECT,
    make_exec_ctx,
    make_loop_state,
)

__all__ = [
    "test_member_planner_plan_gate_records_its_real_name",
    "test_plan_gate_followup_rebuilds_the_member_planner_name",
    "test_root_planner_plan_gate_keeps_the_planner_suffix",
]


def test_member_planner_plan_gate_records_its_real_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.plan_gate_turn.create import _shell_context_inputs

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    meta = {"name": "acme--plan1", "agent_session": "acme", "role_suffix": "--plan1"}
    ctx = make_exec_ctx(tmp_path, "acme--plan1", **meta)
    origin = Path(ctx.artifacts_dir)
    (origin / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")

    inputs = _shell_context_inputs(
        str(tmp_path / "plan.md"),
        tier="tale",
        session_id="session",
        ctx=ctx,
        state=make_loop_state(origin),
    )

    assert inputs["source_plan_agent_name"] == "acme--plan1"
    assert inputs["source_role_suffix"] == "--plan1"


def test_root_planner_plan_gate_keeps_the_planner_suffix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.plan_chain import PLAN_CHAIN_PLAN_SUFFIX
    from sase.plan_gate_turn.create import _shell_context_inputs

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    ctx = make_exec_ctx(tmp_path, "acme")
    origin = Path(ctx.artifacts_dir)
    (origin / "agent_meta.json").write_text(
        json.dumps({"name": "acme"}), encoding="utf-8"
    )

    inputs = _shell_context_inputs(
        str(tmp_path / "plan.md"),
        tier="tale",
        session_id="session",
        ctx=ctx,
        state=make_loop_state(origin),
    )

    assert inputs["source_plan_agent_name"] == "acme--plan"
    assert inputs["source_role_suffix"] == PLAN_CHAIN_PLAN_SUFFIX


@pytest.mark.parametrize(
    "agent_meta",
    [{"agent_session": "acme"}, {}],
    ids=["meta-carries-session", "gate-lane-fallback"],
)
def test_plan_gate_followup_rebuilds_the_member_planner_name(
    tmp_path: Path, agent_meta: dict[str, Any]
) -> None:
    from sase.plan_gate_turn.followup import _rebuild_exec_inputs

    artifacts = tmp_path / "gate"
    artifacts.mkdir()
    meta = {
        "gate_kind": "plan",
        "agent_session": "acme",
        "plan_gate_turn_agent_name": "acme--plan1",
        "plan_gate_turn_source_plan_agent_name": "acme--plan1",
        "plan_gate_turn_source_role_suffix": "--plan1",
        "plan_gate_turn_agent_meta": agent_meta,
        "plan_gate_turn_project_name": PROJECT,
    }

    ctx, state = _rebuild_exec_inputs(str(artifacts), meta)

    assert exec_session_name(ctx) == "acme"
    assert exec_turn_name(ctx, state) == "acme--plan1"
