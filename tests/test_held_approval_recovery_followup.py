"""Follow-up turns launched from a recovered approval gate."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from sase.agent._staged_handoff_approval import STAGED_APPROVAL_CONTEXT_FILENAME
from sase.axe.run_agent_exec_staged_recovery import recover_staged_handoff
from tests._agent_auto_restart_healer_helpers import healer_tmp_home as healer_tmp_home
from tests._held_approval_recovery_helpers import (
    held_approval_project as held_approval_project,
    hold_approval,
)
from tests._held_handoff_helpers import read_json, write_json


@pytest.mark.parametrize("action", ["approve", "feedback", "submit"])
def test_followup_uses_origin(
    project: Path, action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.gate_turn import followup
    from sase.gate_turn.followup_policy import resolve_gate_followup

    origin = hold_approval(project, "questions" if action == "submit" else "plan")
    monkeypatch.setenv(
        "SASE_AGENT_PROJECT_FILE", str(project.parent / "other" / "other.sase")
    )
    result = recover_staged_handoff(str(origin), mode="explicit")
    assert result.adopted and result.destination, result
    member = Path(result.destination["member_artifacts_dir"])
    gate = read_json(member / "agent_meta.json")
    assert gate["agent_session"] == "example"
    assert gate["workspace_dir"] == str(project / "workspace")
    assert (
        gate["continuation_parent_node_id"]
        == read_json(origin / "agent_meta.json")["continuation_node_id"]
    )
    branch: dict[str, Any]
    if action == "approve":

        def prepare(plan_result: Any, ctx: Any, state: Any) -> Any:
            assert ctx.project_name == "proj" and ctx.agent_name == "example"
            assert ctx.workspace_dir == str(project / "workspace")
            assert state.current_prompt == "Review my changes"
            assert state.qa_rounds[0].questions[0]["question"] == "First?"
            return MagicMock(successor=MagicMock(prompt="Implement", relationships={}))

        monkeypatch.setattr(
            "sase.axe.run_agent_exec_plan_accept.prepare_accepted_plan_successor",
            prepare,
        )
        branch = {"action": "approve", "commit_plan": False, "run_coder": True}
    elif action == "feedback":
        branch = {"action": "reject", "feedback": "Try again"}
    else:
        branch = {"answers": [{"selected": ["SQLite"]}]}
    response = {
        "selected_option_ids": [action],
        "option_results": [{"id": action, "result": branch}],
        "feedback": branch.get("feedback"),
    }
    envelope = read_json(Path(gate["gate_bundle_path"]) / "request.json")
    policy = resolve_gate_followup(envelope, gate_state="answered", response=response)
    assert policy
    spawn = MagicMock(
        return_value=MagicMock(agent_name="example--next", artifacts_dir=None, pid=99)
    )
    monkeypatch.setattr(followup, "spawn_turn_agent_session_successor", spawn)
    monkeypatch.setattr(
        "sase.turns.followup_launch._workspace_dir_for_num",
        lambda project_name, workspace_num: str(project / "workspace"),
    )
    launched = followup.launch_gate_followup_agent(
        str(member),
        gate,
        project_name="proj",
        gate_state="answered",
        policy=policy,
        envelope=envelope,
        response=response,
        settle_timeout_seconds=0,
    )
    assert launched.launched, launched
    spawn.assert_called_once()
    call = spawn.call_args.kwargs
    assert call["agent_session"] == "example"
    assert (
        call["workspace_dir"] == str(project / "workspace")
        and call["project_name"] == "proj"
    )
    assert call["predecessor_artifacts_dir"] == str(origin)
    assert call["extra_env"]["SASE_LAUNCH_BEAD_ID"] == "proj-1"
    prompt = call["prompt"]
    if action == "submit":
        assert "Initial question" in prompt and "SQLite" in prompt
    elif action == "feedback":
        assert all(word in prompt for word in ("Try again", "Build this", "First?"))
    else:
        assert "Implement" in prompt


def test_question_followup_keeps_previous_answers(project: Path) -> None:
    from sase.question_gate_turn.followup import question_next_action
    from sase.question_gate_turn.rounds import question_rounds

    origin = hold_approval(project, "questions")
    parent = origin.parent / "20261226141530"
    bundle = parent / "bundle"
    write_json(
        parent / "agent_meta.json",
        {
            "name": "example--earlier",
            "agent_session": "example",
            "gate_kind": "question",
            "gate_bundle_path": str(bundle),
            "question_base_prompt_path": str(parent / "base"),
        },
    )
    (parent / "base").write_text("Initial question")
    write_json(
        bundle / "request.json",
        {"payload": {"questions": [{"question": "Which flavor?"}]}},
    )
    write_json(
        bundle / "response.json",
        {
            "option_results": [
                {"id": "submit", "result": {"answers": [{"selected": ["Vanilla"]}]}}
            ]
        },
    )
    approval = read_json(origin / STAGED_APPROVAL_CONTEXT_FILENAME)
    approval["questions"].update(
        parent_artifacts_dir=str(parent),
        prior_rounds=[dataclasses.asdict(r) for r in question_rounds(str(parent))],
    )
    write_json(origin / STAGED_APPROVAL_CONTEXT_FILENAME, approval)
    result = recover_staged_handoff(str(origin), mode="explicit")
    assert result.adopted and result.destination, result
    gate = Path(result.destination["member_artifacts_dir"])
    prompt = question_next_action(
        artifacts_dir=str(gate),
        meta=read_json(gate / "agent_meta.json"),
        envelope={},
        declared=None,
        response={
            "option_results": [
                {"id": "submit", "result": {"answers": [{"selected": ["SQLite"]}]}}
            ]
        },
    )
    assert prompt and all(
        word in prompt for word in ("Initial question", "Vanilla", "SQLite")
    )
