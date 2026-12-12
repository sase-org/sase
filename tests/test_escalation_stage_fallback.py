"""Adoption fallback from a failed escalation launch to the human gate."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from sase.agent._escalation_publish_fallback import (
    _write_escalation_fallback,
)
from sase.agent.escalation_adopt import (
    _questions_payload_for_fallback,
    read_escalation_fallback,
)
from sase.axe.run_agent_exec import LoopState
from sase.axe.run_agent_exec_staged import StagedInlineContinuation
from sase.axe.run_agent_exec_staged_adopters import _adopt_pipe
from tests._axe_run_agent_exec_helpers import make_exec_ctx
from tests._escalation_helpers import write_stage_meta


def test_fallback_payload_marks_escalation_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.agent.escalation_adopt.fail_incident", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "sase.agent.escalation_adopt.incident_by_id",
        lambda _iid: {"incident_id": "inc-1", "state": "reserved"},
    )
    payload = {
        "prompt": "take over",
        "escalation": {
            "incident_id": "inc-1",
            "trigger": "question",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "predecessor": "sess--code",
            "payload": {
                "questions": [{"question": "Pick one"}],
                "asker_rank": {
                    "trigger": "question",
                    "budget_used": 1,
                    "pipe_depth": 2,
                    "policy_digest": "reserved-digest",
                },
            },
        },
    }
    result = _questions_payload_for_fallback(payload, "provider gone")
    assert result is not None
    assert result["questions"][0]["question"] == "Pick one"
    assert result["asker_rank"]["policy_digest"] == "reserved-digest"
    assert result["escalation_unavailable"] == "escalation failed: provider gone"


def test_adopt_pipe_falls_back_to_questions_on_launch_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "origin"
    artifacts.mkdir()
    write_stage_meta(artifacts)
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "sase-home"))
    captured: dict[str, Any] = {}

    def fake_questions_marker(q_data, ctx, state, **kwargs):
        captured["q_data"] = q_data
        state.question_gate_artifacts_dir = str(tmp_path / "gate")
        return None

    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe.handle_staged_pipe_marker",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("provider gone")),
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_questions.handle_staged_questions_marker",
        fake_questions_marker,
    )
    monkeypatch.setattr(
        "sase.agent.escalation_adopt.fail_incident", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "sase.agent.escalation_adopt.incident_by_id",
        lambda _iid: {"incident_id": "inc-1", "state": "reserved"},
    )
    ctx = replace(
        make_exec_ctx(tmp_path, is_home_mode=False),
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
    )
    continuation = StagedInlineContinuation(ctx=ctx, state=state)
    staged_record = {
        "staged_id": "stage-1",
        "kind": "pipe",
        "payload": {
            "prompt": "take over",
            "escalation": {
                "incident_id": "inc-1",
                "trigger": "question",
                "from_rung": "@medium",
                "to_rung": "@xlarge",
                "predecessor": "sess--code",
                "payload": {
                    "questions": [{"question": "Pick one"}],
                    "asker_rank": {
                        "trigger": "question",
                        "budget_used": 1,
                        "pipe_depth": 2,
                        "policy_digest": "reserved-digest",
                    },
                },
            },
        },
    }
    outcome = _adopt_pipe(
        staged_record,
        {"name": "sess--code", "agent_session": "sess"},
        continuation,
        "reply",
    )
    assert captured["q_data"]["escalation_unavailable"].startswith("escalation failed:")
    assert captured["q_data"]["questions"][0]["question"] == "Pick one"
    assert captured["q_data"]["asker_rank"]["policy_digest"] == "reserved-digest"
    assert read_escalation_fallback(str(artifacts), "stage-1") is not None
    assert outcome.refs["escalation_fallback"] == "true"
    assert "successor_artifacts_dir" not in outcome.refs


def test_write_and_read_escalation_fallback(tmp_path: Path) -> None:
    _write_escalation_fallback(
        str(tmp_path),
        staged_id="stage-1",
        questions=[{"question": "Pick one"}],
        reason="provider gone",
        gate_artifacts_dir="/tmp/gate",
    )
    marker = read_escalation_fallback(str(tmp_path), "stage-1")
    assert marker is not None
    assert marker["reason"] == "provider gone"
    assert read_escalation_fallback(str(tmp_path), "other") is None
