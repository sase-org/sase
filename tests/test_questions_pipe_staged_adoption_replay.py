"""Questions and pipes: adoption replay, successor identity, and recovery."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from typing import Any

import pytest

from sase.agent._agent_session_attach_types import AGENT_SESSION_ATTACH_ENV
from sase.agent.launch_types import AgentLaunchResult
from sase.agent.staged_handoff import read_adoption_receipt, read_staged_successor
from sase.axe.run_agent_exec_staged import (
    CARRIED_CUSTODY_META_KEY,
    StagedInlineContinuation,
    dispatch_completed_staged_handoff,
)
from sase.axe.run_agent_successor import deliver_staged_successor_detached
from sase.main.qa_markdown import QARound
from tests._questions_pipe_staged_adoption_helpers import (
    PROVIDER_RESPONSE,
    continuation_from_custody,
    overwrite_payload,
    patch_pipe_successor_setup,
    stage_pipe,
)
from tests.test_axe_run_agent_exec_questions_gate_turn import (
    example_questions,
    fake_creation,
)
from tests.test_staged_custody_adoption import settled_carry_artifacts
from tests.monitor._fixtures import make_starter_agent


def test_questions_adopter_records_gate_custodian_and_real_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_AGENT", "1")
    artifacts, record = settled_carry_artifacts(tmp_path, monkeypatch)
    overwrite_payload(artifacts, record, {"questions": example_questions()})
    continuation = continuation_from_custody(tmp_path, artifacts)
    member = tmp_path / "gate-member"
    member.mkdir()
    creation = fake_creation(gate_state="pending", artifacts_dir=str(member))
    captured: dict[str, Any] = {}

    monkeypatch.setattr(
        "sase.question_gate_turn.resolve_question_chain_parent", lambda *a, **k: None
    )
    monkeypatch.setattr(
        "sase.question_gate_turn.create_question_gate_turn", lambda *a, **k: creation
    )
    monkeypatch.setattr(
        "sase.main.plan_approve_handler.is_auto_approve_active", lambda: False
    )
    monkeypatch.setattr(
        "sase.history.chat.save_chat_history",
        lambda **kw: captured.update(kw) or "/fake/chat",
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_gate.handle_gate_marker",
        lambda *_a, **_k: "gated",
    )

    result = dispatch_completed_staged_handoff(str(artifacts), continuation)

    assert result is not None and result.adopted
    assert result.outcome == "gated"
    assert captured["response"] == "provider response"
    receipt = read_adoption_receipt(str(artifacts))
    assert receipt is not None and receipt["outcome"] == "adopted"
    assert receipt["refs"]["loop_outcome"] == "gated"
    meta = json.loads((artifacts / "agent_meta.json").read_text(encoding="utf-8"))
    assert meta[CARRIED_CUSTODY_META_KEY][0]["carried_to"] == str(member)
    assert record["kind"] == "questions"


def test_pipe_adopter_records_successor_custodian_and_real_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_AGENT", "1")
    artifacts, record = settled_carry_artifacts(tmp_path, monkeypatch, kind="pipe")
    overwrite_payload(
        artifacts,
        record,
        {
            "prompt": "finish the review",
            "reason": "hand off",
            "model": None,
            "name_token": None,
            "fresh": False,
            "pipe_depth": 0,
        },
    )
    continuation = continuation_from_custody(tmp_path, artifacts)
    successor, _created = patch_pipe_successor_setup(monkeypatch, tmp_path, artifacts)
    captured: dict[str, Any] = {}

    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_handoff.save_chat_history",
        lambda **kw: captured.update(kw) or "/fake/chat",
    )
    result = dispatch_completed_staged_handoff(str(artifacts), continuation)

    assert result is not None and result.adopted
    assert captured["response"] == "provider response"
    assert "## Pipe Hand-off" in (captured.get("extra_sections") or "")
    receipt = read_adoption_receipt(str(artifacts))
    assert receipt is not None and receipt["outcome"] == "adopted"
    assert receipt["refs"]["successor_artifacts_dir"] == str(successor)
    meta = json.loads((artifacts / "agent_meta.json").read_text(encoding="utf-8"))
    assert meta[CARRIED_CUSTODY_META_KEY][0]["carried_to"] == str(successor)


def test_pipe_receipt_replay_restores_same_successor_without_reallocating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_AGENT", "1")
    artifacts, record = settled_carry_artifacts(tmp_path, monkeypatch, kind="pipe")
    overwrite_payload(
        artifacts,
        record,
        {
            "prompt": "finish the review",
            "reason": "hand off",
            "model": None,
            "name_token": None,
            "fresh": False,
            "pipe_depth": 0,
        },
    )
    successor, created = patch_pipe_successor_setup(monkeypatch, tmp_path, artifacts)
    continuation = continuation_from_custody(tmp_path, artifacts)

    first = dispatch_completed_staged_handoff(str(artifacts), continuation)
    replay = dispatch_completed_staged_handoff(
        str(artifacts), continuation_from_custody(tmp_path, artifacts)
    )

    assert first is not None and first.adopted
    assert replay is not None and replay.adopted and replay.already_adopted
    assert created == [str(successor)]
    assert continuation.state.current_artifacts_dir == str(successor)
    assert read_adoption_receipt(str(artifacts))["refs"][
        "successor_artifacts_dir"
    ] == str(successor)


def test_pipe_replay_after_created_child_and_missing_receipt_reuses_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_AGENT", "1")
    artifacts, record = settled_carry_artifacts(tmp_path, monkeypatch, kind="pipe")
    overwrite_payload(
        artifacts,
        record,
        {
            "prompt": "finish the review",
            "reason": "hand off",
            "model": None,
            "name_token": None,
            "fresh": False,
            "pipe_depth": 0,
        },
    )
    successor, created = patch_pipe_successor_setup(monkeypatch, tmp_path, artifacts)
    first_continuation = continuation_from_custody(tmp_path, artifacts)
    first_continuation.state.sdd_spec_path = "/tmp/current-plan.md"
    first_continuation.state.original_agent_timestamp = "20261028120000"
    first_continuation.state.qa_rounds = [
        QARound(questions=[{"question": "continue?"}], answers=[{"selected": ["Yes"]}])
    ]
    first_continuation.state.feedback_bullets = ["keep the review focused"]
    first_continuation.state.feedback_round = 2
    first_continuation.state.continuation_workspace_ref = "/tmp/workspace-facts.json"

    with monkeypatch.context() as context:
        context.setattr(
            "sase.axe.run_agent_exec_staged_dispatch.write_adoption_receipt_locked",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                OSError("simulated crash before receipt")
            ),
        )
        with pytest.raises(OSError, match="simulated crash"):
            dispatch_completed_staged_handoff(str(artifacts), first_continuation)

    assert read_adoption_receipt(str(artifacts)) is None
    manifest = read_staged_successor(str(artifacts), staged_id=record["staged_id"])
    assert manifest is not None and manifest["delivery_state"] == "created"
    replay_continuation = continuation_from_custody(tmp_path, artifacts)
    replay = dispatch_completed_staged_handoff(str(artifacts), replay_continuation)

    assert replay is not None and replay.adopted
    assert created == [str(successor)]
    assert replay_continuation.state.current_artifacts_dir == str(successor)
    assert replay_continuation.state.sdd_spec_path == "/tmp/current-plan.md"
    assert replay_continuation.state.original_agent_timestamp == "20261028120000"
    assert replay_continuation.state.qa_rounds == first_continuation.state.qa_rounds
    assert replay_continuation.state.feedback_bullets == ["keep the review focused"]
    assert replay_continuation.state.feedback_round == 2
    assert replay_continuation.state.continuation_workspace_ref == (
        "/tmp/workspace-facts.json"
    )


def test_numbered_pipe_child_survives_a_crash_and_detached_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real resolver numbers the child once; every later path reuses it."""
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setenv("SASE_AGENT", "1")
    project_file = tmp_path / "project.sase"
    project_file.write_text("RUNNING:\n\nNAME: sase\nSTATUS: Ready\n", encoding="utf-8")
    workspace = {"workspace_dir": str(tmp_path), "workspace_num": 1}
    session = {"agent_session": "agent", "workflow_name": "agent", **workspace}
    make_starter_agent(
        "sase", "20261028110000", "agent--0", role_suffix="--0", **session
    )
    origin = Path(
        make_starter_agent(
            "sase", "20261028120000", "agent--review", role_suffix="--review", **session
        )
    )
    staged_id = str(stage_pipe(origin, name_token="review")["staged_id"])
    # Finalizer settlement has its own coverage; adoption starts once it passed.
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_dispatch.finalizer_settlement_refusal",
        lambda *_args, **_kwargs: None,
    )

    def adopt() -> StagedInlineContinuation:
        continuation = continuation_from_custody(tmp_path, origin)
        continuation = replace(
            continuation,
            ctx=replace(
                continuation.ctx,
                agent_name="agent--review",
                project_file=str(project_file),
            ),
        )
        dispatch_completed_staged_handoff(str(origin), continuation)
        return continuation

    def saved_successor() -> dict[str, Any]:
        record = read_staged_successor(str(origin), staged_id=staged_id)
        assert record is not None and record["delivery_state"] == "created"
        return record["successor"]

    def children() -> list[dict[str, Any]]:
        metas = [
            json.loads(path.read_text(encoding="utf-8"))
            for path in (tmp_path / ".sase" / "projects").rglob("agent_meta.json")
        ]
        return [meta for meta in metas if meta.get("staged_handoff_id") == staged_id]

    with monkeypatch.context() as context:
        context.setattr(
            "sase.axe.run_agent_exec_staged_dispatch.write_adoption_receipt_locked",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                OSError("simulated crash before receipt")
            ),
        )
        with pytest.raises(OSError, match="simulated crash"):
            adopt()
    assert read_adoption_receipt(str(origin)) is None
    created = saved_successor()
    assert created["agent_name"] == "agent--review_2"

    state = adopt().state

    receipt = read_adoption_receipt(str(origin))
    assert receipt is not None and receipt["outcome"] == "adopted"
    assert saved_successor()["launch_identity"] == created["launch_identity"]
    assert state.current_role_suffix == "--review_2"
    assert state.current_artifacts_dir == created["artifacts_dir"]
    (child,) = children()
    assert child["staged_successor_launch_id"] == created["launch_identity"]
    assert (child["name"], child["agent_session_role"]) == ("agent--review_2", "review")

    # The runner dies before its provider starts, so recovery launches the child.
    launches: list[dict[str, Any]] = []

    def spawn(**kwargs: Any) -> AgentLaunchResult:
        launches.append(kwargs)
        return AgentLaunchResult(
            pid=123, workspace_num=1, workspace_dir=str(tmp_path), output_path="/tmp/o"
        )

    monkeypatch.setattr("sase.agent.detached_child.spawn_detached_child", spawn)
    monkeypatch.setattr(
        "sase.agent.process_tree.process_is_running", lambda _pid: False
    )
    delivery = deliver_staged_successor_detached(str(origin), staged_id)

    assert delivery.state == "submitted", delivery
    (launch,) = launches
    plan = json.loads(launch["extra_env"][AGENT_SESSION_ATTACH_ENV])
    assert plan["agent_name"] == "agent--review_2"
    assert plan["role_suffix"] == "--review_2"
    assert plan["agent_session_role"] == "review"
    assert len(children()) == 1
