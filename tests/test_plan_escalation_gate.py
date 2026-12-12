"""Escalation facts carried from a staged plan to its approval gate."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from sase.axe.run_agent_exec import LoopState
from sase.plan_gate import _plan_action_data, build_plan_approval_gate_spec
from tests._axe_run_agent_exec_helpers import make_exec_ctx
from tests._escalation_helpers import write_stage_meta
from tests.conftest import redirect_sase_home
from tests.plan_command_handler_helpers import (
    VALID_TALE,
    clear_bead_work_association_env,
)


@pytest.fixture(autouse=True)
def _clear_bead_work_association_env_fixture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_bead_work_association_env(monkeypatch)


def test_plan_action_data_records_asker_rank() -> None:
    action_data = _plan_action_data(
        original_plan_file="/tmp/plan.md",
        session_id="s1",
        agent_name="agent",
        agent_model=None,
        agent_llm_provider=None,
        agent_runtime=None,
        agent_vcs_tag=None,
        asker_rank={
            "rung": "@medium",
            "resolved_concrete": "c",
            "requested_alias": "@medium",
            "alias_trail": [],
            "policy_digest": "v1",
            "pinned_exempt": False,
        },
        escalation_unavailable="escalation unavailable: no candidate",
        forward_category="secret",
    )
    assert action_data["asker_rung"] == "@medium"
    assert action_data["asker_policy_digest"] == "v1"
    assert json.loads(action_data["asker_rank"])["rung"] == "@medium"
    assert (
        action_data["escalation_unavailable"] == "escalation unavailable: no candidate"
    )
    assert action_data["forward_category"] == "secret"


def test_plan_gate_spec_carries_asker_rank(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan_file = tmp_path / "plan.md"
    plan_file.write_text(VALID_TALE, encoding="utf-8")
    spec = build_plan_approval_gate_spec(
        plan_file,
        "s1",
        asker_rank={"rung": "@xlarge", "policy_digest": "v9"},
    )
    action_data = spec["presentation"]["action_data"]
    assert action_data["asker_rung"] == "@xlarge"
    assert action_data["asker_policy_digest"] == "v9"


def test_plan_adoption_threads_asker_fields_to_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.axe.run_agent_exec_plan import handle_staged_plan_marker

    sase_home = tmp_path / ".sase"
    redirect_sase_home(monkeypatch, sase_home)
    ctx_seed = make_exec_ctx(tmp_path, is_home_mode=False)
    artifacts = Path(ctx_seed.artifacts_dir)
    write_stage_meta(artifacts)
    plan_file = tmp_path / "plan.md"
    plan_file.write_text(VALID_TALE, encoding="utf-8")
    captured: dict[str, Any] = {}

    def fake_create(
        plan_file_arg: str,
        *,
        session_id: str,
        ctx: Any,
        state: Any,
        agent_runtime: Any,
        approval_context: Any = None,
        asker_rank: Any = None,
        escalation_unavailable: Any = None,
        forward_category: Any = None,
        allow_auto: bool = True,
    ) -> Any:
        captured.update(
            {
                "allow_auto": allow_auto,
                "asker_rank": asker_rank,
                "escalation_unavailable": escalation_unavailable,
                "forward_category": forward_category,
            }
        )
        creation = MagicMock()
        creation.should_handoff = True
        creation.record = MagicMock(
            artifacts_dir=str(artifacts / "gate"),
            gate_id="gate-1",
            member_agent_name="member",
            kind="plan",
        )
        creation.gate = MagicMock(notification_id=None)
        return creation

    monkeypatch.setattr("sase.plan_gate_turn.create_plan_gate_turn", fake_create)
    monkeypatch.setattr(
        "sase.history.chat.save_chat_history", lambda **_kwargs: str(artifacts / "c.md")
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_gate.handle_gate_marker",
        lambda *_args, **_kwargs: "gate_outcome",
    )
    ctx = replace(
        ctx_seed,
        artifacts_dir=str(artifacts),
        agent_name="sess",
    )
    state = LoopState(
        current_prompt="p",
        current_role_suffix="--code",
        current_artifacts_dir=str(artifacts),
        loop_outcome="completed",
        sdd_spec_path=None,
        original_prompt="p",
        question_base_prompt="p",
        question_base_authored_request="p",
        authored_local_request="p",
        initial_authored_local_request="p",
    )
    handle_staged_plan_marker(
        {
            "plan_file": str(plan_file),
            "asker_rank": {"rung": "@medium", "policy_digest": "v1"},
            "escalation_unavailable": "escalation failed: provider gone",
            "forward_category": "secret",
        },
        ctx,
        state,
        planner_response="reply",
        staged_id="stage-1",
    )
    assert captured["asker_rank"] == {"rung": "@medium", "policy_digest": "v1"}
    assert captured["escalation_unavailable"] == "escalation failed: provider gone"
    assert captured["forward_category"] == "secret"
    # A live adoption still honours the creator's own autonomy record.
    assert captured["allow_auto"] is True
