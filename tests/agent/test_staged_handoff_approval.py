"""Tests for staged approval inputs that must survive adoption retries."""

from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from sase.agent._staged_handoff_approval import ensure_staged_approval_context_locked
from sase.agent.staged_handoff import acquire_adoption_lock
from sase.axe.run_agent_exec_plan import handle_staged_plan_marker
from sase.main.qa_markdown import QARound
from tests._axe_run_agent_exec_plan_helpers import make_ctx, make_state


def test_plan_approval_context_freezes_creator_policy_and_request_identity(
    tmp_path: Path, monkeypatch
) -> None:
    ctx = make_ctx(tmp_path)
    state = make_state(tmp_path)
    continuation = type("Continuation", (), {"ctx": ctx, "state": state})()
    staged_record = {"staged_id": "stage-plan-1", "kind": "plan"}
    metadata = {
        "name": "original-planner",
        "model": "model-one",
        "auto_approve_argument": "epic",
    }
    monkeypatch.setenv("SASE_AGENT", "original-agent")
    monkeypatch.setenv("SASE_AGENT_CL_NAME", "original-change")

    with acquire_adoption_lock(Path(state.current_artifacts_dir)):
        first = ensure_staged_approval_context_locked(
            staged_record,
            artifacts_dir=state.current_artifacts_dir,
            run_metadata=metadata,
            continuation=continuation,
        )

    monkeypatch.setenv("SASE_AGENT", "replacement-agent")
    monkeypatch.setenv("SASE_AGENT_CL_NAME", "replacement-change")
    metadata.update(
        name="replacement-planner",
        model="model-two",
        auto_approve_argument="tale",
    )
    state.current_prompt = "changed on retry"
    with acquire_adoption_lock(Path(state.current_artifacts_dir)):
        replay = ensure_staged_approval_context_locked(
            staged_record,
            artifacts_dir=state.current_artifacts_dir,
            run_metadata=metadata,
            continuation=continuation,
        )

    assert replay == first
    assert replay["session_id"] == "stage-plan-1"
    assert replay["plan"]["auto_action"] == "epic"
    assert replay["creator"]["agent"] == "original-agent"
    assert replay["creator"]["agent_cl_name"] == "original-change"


def test_question_approval_context_freezes_base_prompt_rounds_and_auto_policy(
    tmp_path: Path, monkeypatch
) -> None:
    ctx = make_ctx(tmp_path)
    state = make_state(tmp_path)
    state.question_gate_artifacts_dir = str(tmp_path / "parent-question-gate")
    continuation = type("Continuation", (), {"ctx": ctx, "state": state})()
    staged_record = {"staged_id": "stage-question-1", "kind": "questions"}
    round_one = QARound(
        questions=[{"question": "Database?"}],
        answers=[{"question": "Database?", "selected": ["SQLite"]}],
        global_note="Keep it local",
    )
    metadata = {"name": "original-agent", "auto_approve_argument": ""}
    monkeypatch.setattr(
        "sase.question_gate_turn.question_base_prompt", lambda _parent: "frozen base"
    )
    monkeypatch.setattr(
        "sase.question_gate_turn.question_rounds", lambda _parent: [round_one]
    )

    with acquire_adoption_lock(Path(state.current_artifacts_dir)):
        first = ensure_staged_approval_context_locked(
            staged_record,
            artifacts_dir=state.current_artifacts_dir,
            run_metadata=metadata,
            continuation=continuation,
        )

    monkeypatch.setattr(
        "sase.question_gate_turn.question_base_prompt", lambda _parent: "changed base"
    )
    monkeypatch.setattr("sase.question_gate_turn.question_rounds", lambda _parent: [])
    metadata["auto_approve_argument"] = None
    with acquire_adoption_lock(Path(state.current_artifacts_dir)):
        replay = ensure_staged_approval_context_locked(
            staged_record,
            artifacts_dir=state.current_artifacts_dir,
            run_metadata=metadata,
            continuation=continuation,
        )

    assert replay == first
    assert replay["questions"]["base_prompt"] == "frozen base"
    assert replay["questions"]["prior_rounds"] == [
        {
            "questions": [{"question": "Database?"}],
            "answers": [{"question": "Database?", "selected": ["SQLite"]}],
            "global_note": "Keep it local",
        }
    ]
    assert replay["questions"]["auto_enabled"] is True


def test_plan_approval_context_freezes_the_session_runtime(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    state = make_state(tmp_path)
    continuation = type("Continuation", (), {"ctx": ctx, "state": state})()
    staged_record = {"staged_id": "stage-plan-2", "kind": "plan"}
    metadata = {"name": "foo--code", "agent_session": "foo"}
    artifacts = Path(state.current_artifacts_dir)
    (artifacts / "agent_meta.json").write_text(json.dumps(metadata))

    with patch(
        "sase.agent.session_runtime.agent_session_runtime_seconds",
        side_effect=[15_780.0, 99_999.0],
    ) as seconds:
        contexts = []
        for _attempt in range(2):
            with acquire_adoption_lock(artifacts):
                contexts.append(
                    ensure_staged_approval_context_locked(
                        staged_record,
                        artifacts_dir=str(artifacts),
                        run_metadata=metadata,
                        continuation=continuation,
                    )
                )

    assert [item["creator"]["agent_runtime"] for item in contexts] == ["4h23m"] * 2
    seconds.assert_called_once()
    assert seconds.call_args.args == (str(artifacts),)


@pytest.mark.parametrize(
    ("creator", "republish", "expected"),
    [
        ({"agent_runtime": "4h23m"}, False, "4h23m"),
        ({"agent_runtime": "4h23m"}, True, "4h23m"),
        ({}, True, "computed"),
    ],
)
def test_plan_gate_runtime_never_adds_idle_time(
    tmp_path: Path, creator: dict[str, str], republish: bool, expected: str
) -> None:
    ctx = make_ctx(tmp_path)
    state = make_state(tmp_path)
    plan_file = tmp_path / "plan.md"
    plan_file.write_text("# Plan\n")
    requested = datetime(2026, 6, 17, 18, 0, tzinfo=UTC)
    context = {
        "creator": creator,
        "execution": {},
        "session_id": "stage-plan-3",
        "request_timestamp": requested.timestamp(),
    }

    with (
        patch(
            "sase.axe.run_agent_exec_plan.format_agent_session_runtime",
            return_value="computed",
        ) as runtime,
        patch("sase.plan_gate_turn.create_plan_gate_turn") as gate,
        patch("sase.axe.run_agent_exec_gate.link_republished_gate"),
        patch("sase.axe.run_agent_exec_gate.handle_gate_marker"),
        patch("sase.axe.run_agent_exec_plan.save_planner_chat"),
        patch("sase.axe.run_agent_exec_plan.update_meta_suffix"),
    ):
        gate.return_value = MagicMock(should_handoff=True)
        handle_staged_plan_marker(
            {"plan_file": str(plan_file)},
            ctx,
            state,
            planner_response="",
            approval_context=context,
            republish=republish,
        )

    assert gate.call_args.kwargs["agent_runtime"] == expected
    if creator:
        runtime.assert_not_called()
    else:
        assert runtime.call_args.kwargs["completion_time"] == requested
