"""Question marker gate-shell handoff."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from sase.axe import run_agent_exec_questions as questions_mod
from sase.gate_turn.models import GateTurnRecord
from tests._staged_handoff_adoption import handle_questions_marker
from sase.gate_turn.transaction import GateTurnCreation
from sase.main.qa_markdown import QARound
from sase.notification_gates.model_results import GateCreationResult
from tests._axe_run_agent_exec_plan_followup_prompt_helpers import patch_plan_deps
from tests._axe_run_agent_exec_plan_helpers import make_ctx, make_state

pytestmark = pytest.mark.usefixtures(patch_plan_deps.__name__)


def _fake_record(*, gate_state: str, artifacts_dir: str) -> GateTurnRecord:
    return GateTurnRecord(
        gate_id="round-1",
        member_agent_name="test_agent--gate",
        lane="test_agent",
        project_name="test_proj",
        artifacts_dir=artifacts_dir,
        timestamp="20260826120000",
        kind="question",
        gate_state=gate_state,  # type: ignore[arg-type]
        start_status="QUESTION",
        stop_status="ANSWERED",
        accent="#FFAF00",
        label="Question",
        reason="wait for reviewer",
        creator_agent="test_agent",
        bundle_path="/tmp/bundle",
        notification_id="notif-1",
        timeout_seconds=86400.0,
        request_fingerprint=None,
        workspace_policy="inherit",
    )


def fake_creation(*, gate_state: str, artifacts_dir: str) -> GateTurnCreation:
    gate = GateCreationResult(
        schema_version=3,
        notification_id="notif-1" if gate_state == "pending" else None,
        request_id="round-1",
        kind="question",
        bundle_path=Path("/tmp/bundle"),
        request_path=Path("/tmp/bundle/request.json"),
        response_path=Path("/tmp/bundle/response.json"),
        preview_path=None,
        continuation_mode="agent_question",
        auto_resolution={},
        hashes={},
    )
    record = _fake_record(gate_state=gate_state, artifacts_dir=artifacts_dir)
    return GateTurnCreation(
        gate=gate, record=record, project_file=None, claim_move=None, cl_name=None
    )


def example_questions() -> list[dict[str, Any]]:
    return [
        {
            "question": "Which database?",
            "options": [{"label": "SQLite"}, {"label": "PostgreSQL"}],
        }
    ]


def test_non_auto_creates_a_gate_turn_and_ends_gated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = make_ctx(tmp_path)
    state = make_state(tmp_path)

    creation = fake_creation(
        gate_state="pending", artifacts_dir=str(tmp_path / "gate-member")
    )
    (tmp_path / "gate-member").mkdir()

    monkeypatch.setattr(
        "sase.question_gate_turn.resolve_question_chain_parent", lambda *a, **k: None
    )
    monkeypatch.setattr(
        "sase.question_gate_turn.create_question_gate_turn", lambda *a, **k: creation
    )
    monkeypatch.setattr(
        "sase.main.plan_approve_handler.is_auto_approve_active", lambda: False
    )

    def fail_wait_for_gate(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("wait_for_gate must not be called")

    monkeypatch.setattr(
        "sase.notification_gates.poller.wait_for_gate", fail_wait_for_gate
    )

    gate_marker_calls: list[dict[str, Any]] = []

    def fake_handle_gate_marker(
        gate_data: dict[str, Any], _ctx: Any, _state: Any, **_kwargs: Any
    ) -> str:
        gate_marker_calls.append(gate_data)
        return "gated"

    monkeypatch.setattr(
        "sase.axe.run_agent_exec_gate.handle_gate_marker", fake_handle_gate_marker
    )

    outcome = handle_questions_marker({"questions": example_questions()}, ctx, state)

    assert outcome == "gated"
    assert state.question_gate_artifacts_dir == creation.record.artifacts_dir
    assert gate_marker_calls == [
        {
            "gate_id": "round-1",
            "member_artifacts_dir": str(tmp_path / "gate-member"),
            "member_agent_name": "test_agent--gate",
            "kind": "question",
        }
    ]
    assert not (Path(state.current_artifacts_dir) / "pending_question.json").exists()


@pytest.mark.parametrize("profile", ["standard", "question_fixture"])
def test_auto_continues_in_process_with_no_second_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    ctx = make_ctx(tmp_path)
    state = make_state(tmp_path)

    from sase.autonomy.record import resolve_selection
    from sase.notification_gates.service import create_gate
    from sase.user_question_actions import user_question_gate_spec
    from tests.autonomy_contract.harness import (
        isolated_gate_dirs,
        question_first_fixture_record,
        write_meta,
    )

    isolated_gate_dirs(monkeypatch, tmp_path)
    record = (
        question_first_fixture_record()
        if profile == "question_fixture"
        else resolve_selection("")
    )
    write_meta(Path(state.current_artifacts_dir), {"autonomy": record})
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", state.current_artifacts_dir)
    gate = create_gate(
        user_question_gate_spec(example_questions(), session_id="round-1", auto=True)
    )
    answered = gate.auto_resolution["policy"]["outcome"] == "auto"
    creation = GateTurnCreation(
        gate=gate,
        record=_fake_record(
            gate_state="answered" if answered else "pending",
            artifacts_dir=str(tmp_path / "gate-member"),
        ),
        project_file=None,
        claim_move=None,
        cl_name=None,
    )
    (tmp_path / "gate-member").mkdir()
    assert creation.should_handoff is (profile == "standard")

    monkeypatch.setattr(
        "sase.question_gate_turn.resolve_question_chain_parent", lambda *a, **k: None
    )
    monkeypatch.setattr(
        "sase.question_gate_turn.create_question_gate_turn", lambda *a, **k: creation
    )
    monkeypatch.setattr(
        "sase.main.plan_approve_handler.is_auto_approve_active", lambda: True
    )
    monkeypatch.setattr(
        "sase.question_gate_turn.question_rounds",
        lambda *a, **k: [
            QARound(
                questions=example_questions(),
                answers=[
                    {
                        "question": "Which database?",
                        "selected": ["SQLite"],
                        "custom_feedback": None,
                    }
                ],
                global_note=None,
            )
        ],
    )

    successor_calls: list[Any] = []
    monkeypatch.setattr(
        questions_mod,
        "continue_as_successor",
        lambda *a, **k: successor_calls.append((a, k)),
    )

    handoff = MagicMock(return_value="gated")
    monkeypatch.setattr("sase.axe.run_agent_exec_gate.handle_gate_marker", handoff)

    outcome = handle_questions_marker({"questions": example_questions()}, ctx, state)

    if profile == "standard":
        assert outcome == "gated"
        assert not successor_calls
        handoff.assert_called_once()
        return
    assert outcome is None
    assert len(successor_calls) == 1
    handoff.assert_not_called()
    (_args, kwargs) = successor_calls[0]
    successor_request = _args[2]
    assert "Which database?" in successor_request.prompt


def test_staged_questions_gated_keeps_real_response_and_skips_synthetic_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = make_ctx(tmp_path)
    state = make_state(tmp_path)
    creation = fake_creation(
        gate_state="pending", artifacts_dir=str(tmp_path / "gate-member")
    )
    (tmp_path / "gate-member").mkdir()
    monkeypatch.setattr(
        "sase.question_gate_turn.resolve_question_chain_parent", lambda *a, **k: None
    )
    monkeypatch.setattr(
        "sase.question_gate_turn.create_question_gate_turn", lambda *a, **k: creation
    )
    monkeypatch.setattr(
        "sase.main.plan_approve_handler.is_auto_approve_active", lambda: False
    )
    captured: dict[str, Any] = {}
    gate_calls: list[dict[str, Any]] = []

    def fake_handle_gate_marker(
        gate_data: dict[str, Any], _ctx: Any, _state: Any, **kwargs: Any
    ) -> str:
        gate_calls.append({"data": gate_data, **kwargs})
        return "gated"

    monkeypatch.setattr(
        "sase.axe.run_agent_exec_gate.handle_gate_marker", fake_handle_gate_marker
    )

    # ``patch_plan_deps`` already mocks this target. The shared ``monkeypatch``
    # undoes after it, which would put that mock back for the rest of the worker.
    with monkeypatch.context() as patch:
        patch.setattr(
            "sase.history.chat.save_chat_history",
            lambda **kw: captured.update(kw) or "/fake/chat",
        )
        outcome = questions_mod.handle_staged_questions_marker(
            {"questions": example_questions()},
            ctx,
            state,
            provider_response="The model's actual final response.",
        )

    assert outcome == "gated"
    assert captured["response"] == "The model's actual final response."
    assert "persist_chat" not in gate_calls[0]


def test_gated_handoff_publishes_starter_continuation_node(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    ctx = make_ctx(tmp_path)
    state = make_state(tmp_path)
    creation = fake_creation(
        gate_state="pending", artifacts_dir=str(tmp_path / "gate-member")
    )
    (tmp_path / "gate-member").mkdir()
    (tmp_path / "gate-member" / "agent_meta.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        "sase.question_gate_turn.resolve_question_chain_parent", lambda *a, **k: None
    )
    monkeypatch.setattr(
        "sase.question_gate_turn.create_question_gate_turn", lambda *a, **k: creation
    )
    monkeypatch.setattr(
        "sase.main.plan_approve_handler.is_auto_approve_active", lambda: False
    )

    outcome = handle_questions_marker({"questions": example_questions()}, ctx, state)

    assert outcome == "gated"
    starter_meta = json.loads(
        (Path(state.current_artifacts_dir) / "agent_meta.json").read_text(
            encoding="utf-8"
        )
    )
    assert starter_meta.get("continuation_node_ref")
    manifest = json.loads(
        (
            Path(state.current_artifacts_dir) / "continuation" / "manifest.json"
        ).read_text(encoding="utf-8")
    )
    assert manifest["node_ref"] == starter_meta["continuation_node_ref"]
    member_meta = json.loads(
        (Path(creation.record.artifacts_dir) / "agent_meta.json").read_text(
            encoding="utf-8"
        )
    )
    assert member_meta["continuation_parent_node_ids"] == [manifest["node_id"]]
