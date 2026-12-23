"""Questions/pipe staged adoption, carry inheritance, and mixed dispositions."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from typing import Any

import pytest

from sase.agent.launch_types import AgentLaunchResult
from sase.agent.staged_handoff import (
    build_pipe_staged_record,
    build_questions_staged_record,
    read_adoption_receipt,
    read_staged_successor,
    write_staged_handoff,
    write_staged_handoff_response,
)
from sase.agent._agent_session_attach_types import (
    AGENT_SESSION_ATTACH_ENV,
    AgentSessionAttachLaunchPlan,
)
from sase.axe.run_agent_exec_staged import (
    CARRIED_CUSTODY_META_KEY,
    StagedInlineContinuation,
    dispatch_completed_staged_handoff,
)
from sase.axe.run_agent_successor import deliver_staged_successor_detached
from sase.finalizers.commit import StitchCommandResult
from sase.finalizers.controller_context import ensure_current_declaration
from sase.finalizers.plan import resolve_and_persist_finalizer_plan
from sase.llm_provider.types import InvokeResult
from sase.main.qa_markdown import QARound
from sase.macro.directives import PromptDirectives
from tests.finalizers_carry_test_helpers import submit_repository_actions
from tests.finalizers_protocol_harness_test_helpers import run_controller
from tests.monitor._fixtures import make_starter_agent
from tests.staged_handoff_acceptance_helpers import (
    PLANNER_RESPONSE,
    dual_dirty,
    make_continuation,
    named_stitch,
    patch_dirty_for_settlement,
    prepare_dual_repo_env,
)
from tests.test_axe_run_agent_exec_questions_gate_turn import (
    _fake_creation,
    _questions,
)
from tests.test_staged_custody_adoption import _settled_carry_artifacts

PROVIDER_RESPONSE = PLANNER_RESPONSE


def _stage_questions(
    artifacts: Path, questions: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    record = build_questions_staged_record(
        questions=questions or _questions(),
        dirty_obligations_at_stage=[],
        created_at="2020-01-01T00:00:00Z",
    )
    write_staged_handoff(record, artifacts_dir=str(artifacts))
    write_staged_handoff_response(
        str(record["staged_id"]),
        PROVIDER_RESPONSE,
        artifacts_dir=str(artifacts),
    )
    return record


def _stage_pipe(
    artifacts: Path,
    *,
    prompt: str = "finish the review",
    name_token: str | None = None,
) -> dict[str, Any]:
    record = build_pipe_staged_record(
        payload={
            "prompt": prompt,
            "reason": "hand off",
            "model": None,
            "name_token": name_token,
            "fresh": False,
            "pipe_depth": 0,
        },
        dirty_obligations_at_stage=[],
        created_at="2020-01-01T00:00:00Z",
    )
    write_staged_handoff(record, artifacts_dir=str(artifacts))
    write_staged_handoff_response(
        str(record["staged_id"]),
        PROVIDER_RESPONSE,
        artifacts_dir=str(artifacts),
    )
    return record


def _overwrite_payload(
    artifacts: Path, record: dict[str, Any], payload: dict[str, Any]
) -> None:
    record["payload"] = payload
    (artifacts / ".sase_handoff_staged.json").write_text(
        json.dumps(record), encoding="utf-8"
    )


def test_questions_adopter_records_gate_custodian_and_real_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_AGENT", "1")
    artifacts, record = _settled_carry_artifacts(tmp_path, monkeypatch)
    _overwrite_payload(artifacts, record, {"questions": _questions()})
    continuation = _continuation_from_custody(tmp_path, artifacts)
    member = tmp_path / "gate-member"
    member.mkdir()
    creation = _fake_creation(gate_state="pending", artifacts_dir=str(member))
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
    artifacts, record = _settled_carry_artifacts(tmp_path, monkeypatch, kind="pipe")
    _overwrite_payload(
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
    continuation = _continuation_from_custody(tmp_path, artifacts)
    successor, _created = _patch_pipe_successor_setup(monkeypatch, tmp_path, artifacts)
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


def _patch_pipe_successor_setup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    artifacts: Path,
    *,
    parent_name: str = "agent",
) -> tuple[Path, list[str]]:
    successor = tmp_path / "pipe-successor"
    created: list[str] = []
    plan = AgentSessionAttachLaunchPlan(
        parent_arg=parent_name,
        suffix_arg="--1",
        parent_name=parent_name,
        parent_base=parent_name,
        parent_timestamp="20261028120000",
        parent_artifacts_dir=str(artifacts),
        role_suffix="--1",
        agent_name=f"{parent_name}--1",
        agent_session_role="feedback",
        parent_agent_session_member_name=parent_name,
        parent_agent_session_role_suffix="--0",
        parent_needs_rename=False,
        parent_project_name="sase",
        parent_cl_name="test-cl",
        parent_workspace_dir=str(tmp_path),
        parent_workspace_num=1,
    )

    def create(*_args: object, **kwargs: Any) -> str:
        created.append(str(successor))
        successor.mkdir(exist_ok=True)
        relationships = kwargs["relationships"]
        (successor / "agent_meta.json").write_text(
            json.dumps(
                {
                    "name": kwargs["agent_name_override"],
                    "staged_handoff_id": relationships["staged_handoff_id"],
                    "staged_successor_launch_id": relationships[
                        "staged_successor_launch_id"
                    ],
                }
            ),
            encoding="utf-8",
        )
        return str(successor)

    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_staged.allocate_agent_session_child_suffix",
        lambda *_args, **_kwargs: "--1",
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_staged.reserve_launch_timestamp_batch",
        lambda _count: ["20261031010101"],
    )
    monkeypatch.setattr(
        "sase.artifacts.launch_artifacts_dir", lambda *_args: str(successor)
    )
    monkeypatch.setattr(
        "sase.agent._agent_session_attach_resolution.resolve_agent_session_attach_plan",
        lambda *_args, **_kwargs: plan,
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_handoff.create_followup_artifacts", create
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_handoff.promote_to_workflow",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_handoff._store_followup_prompt_artifact",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_handoff.save_chat_history",
        lambda **_kwargs: "/fake/pipe-chat",
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_handoff.update_meta_field", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_handoff.update_step_marker_chat_path",
        lambda *_a, **_k: None,
    )
    return successor, created


def test_pipe_receipt_replay_restores_same_successor_without_reallocating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_AGENT", "1")
    artifacts, record = _settled_carry_artifacts(tmp_path, monkeypatch, kind="pipe")
    _overwrite_payload(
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
    successor, created = _patch_pipe_successor_setup(monkeypatch, tmp_path, artifacts)
    continuation = _continuation_from_custody(tmp_path, artifacts)

    first = dispatch_completed_staged_handoff(str(artifacts), continuation)
    replay = dispatch_completed_staged_handoff(
        str(artifacts), _continuation_from_custody(tmp_path, artifacts)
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
    artifacts, record = _settled_carry_artifacts(tmp_path, monkeypatch, kind="pipe")
    _overwrite_payload(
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
    successor, created = _patch_pipe_successor_setup(monkeypatch, tmp_path, artifacts)
    first_continuation = _continuation_from_custody(tmp_path, artifacts)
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
    replay_continuation = _continuation_from_custody(tmp_path, artifacts)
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
    staged_id = str(_stage_pipe(origin, name_token="review")["staged_id"])
    # Finalizer settlement has its own coverage; adoption starts once it passed.
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_dispatch.finalizer_settlement_refusal",
        lambda *_args, **_kwargs: None,
    )

    def adopt() -> StagedInlineContinuation:
        continuation = _continuation_from_custody(tmp_path, origin)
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


def _continuation_from_custody(
    tmp_path: Path, artifacts: Path
) -> StagedInlineContinuation:
    from tests.test_staged_custody_adoption import _continuation

    contexts = list(tmp_path.glob("runner-context-*"))
    context_root = tmp_path / f"runner-context-{len(contexts)}"
    context_root.mkdir()
    return _continuation(context_root, artifacts)


def test_dirty_questions_without_declaration_carries_then_followup_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, linked, artifacts, _plan_file = prepare_dual_repo_env(tmp_path, monkeypatch)
    dirty = dual_dirty(repo, linked)
    _stage_questions(artifacts)
    patch_dirty_for_settlement(monkeypatch, repo, dirty)
    origin_calls: list[str] = []
    monkeypatch.setattr(
        "sase.finalizers.commit_execution.run_stitch_create",
        named_stitch(artifacts, dirty, origin_calls),
    )
    resolve_and_persist_finalizer_plan(PromptDirectives(), artifacts_dir=str(artifacts))

    ensure_current_declaration(
        provider=object(),
        invoke_result=InvokeResult(content=PROVIDER_RESPONSE),
        model_tier="large",
        suppress_output=True,
        model_override=None,
        artifacts_dir=str(artifacts),
        options=None,
        original_prompt="test",
    )
    run_controller(artifacts)
    assert origin_calls == []
    accepted = json.loads(
        (artifacts / "final_submission.json").read_text(encoding="utf-8")
    )
    assert accepted["synthesized"]["kind"] == "handoff_carry"

    member = tmp_path / "gate-member"
    member.mkdir()
    creation = _fake_creation(gate_state="answered", artifacts_dir=str(member))
    successor = tmp_path / "followup"
    inherit_calls: list[tuple[str, str]] = []

    def create(*_a: object, prev_artifacts_dir: str | None = None, **_k: object) -> str:
        successor.mkdir(exist_ok=True)
        (successor / "agent_meta.json").write_text("{}", encoding="utf-8")
        if prev_artifacts_dir:
            inherit_calls.append((prev_artifacts_dir, str(successor)))
            from sase.llm_provider.commit_finalizer_inheritance import (
                inherit_commit_finalizer_responsibility,
            )

            inherit_commit_finalizer_responsibility(
                parent_artifacts_dir=prev_artifacts_dir,
                child_artifacts_dir=str(successor),
                predecessor_name="agent-1",
                successor_name="agent-1--1",
                project_name="sase",
                parent_workspace_dir=str(repo),
                child_workspace_dir=str(repo),
                workspace_num=1,
            )
        return str(successor)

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
        lambda *_a, **_k: [],
    )
    monkeypatch.setattr(
        "sase.history.chat.save_chat_history",
        lambda **_kw: "/fake/chat",
    )

    def fake_continue(_ctx: object, state: Any, _request: object, **_k: object) -> str:
        create(prev_artifacts_dir=state.current_artifacts_dir)
        state.current_artifacts_dir = str(successor)
        return "agent-1--1"

    monkeypatch.setattr(
        "sase.axe.run_agent_exec_questions.continue_as_successor",
        fake_continue,
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_questions.update_meta_field", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_questions.update_step_marker_chat_path",
        lambda *_a, **_k: None,
    )

    ctx, state = make_continuation(tmp_path, artifacts)
    result = dispatch_completed_staged_handoff(
        str(artifacts), StagedInlineContinuation(ctx=ctx, state=state)
    )
    assert result is not None and result.adopted
    assert inherit_calls == [(str(artifacts), str(successor))]

    follow_calls: list[str] = []
    follow_dirty = dual_dirty(repo, linked)
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(successor))
    monkeypatch.setattr(
        "sase.finalizers.commit_execution.run_stitch_create",
        named_stitch(successor, follow_dirty, follow_calls),
    )
    patch_dirty_for_settlement(monkeypatch, repo, follow_dirty)
    submit_repository_actions(successor, default_action="commit", persist_plan=True)
    run_controller(successor)
    assert follow_calls == ["main", "plans"]


def test_pipe_successor_inherits_carried_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, linked, artifacts, _plan_file = prepare_dual_repo_env(tmp_path, monkeypatch)
    dirty = dual_dirty(repo, linked)
    _stage_pipe(artifacts)
    patch_dirty_for_settlement(monkeypatch, repo, dirty)
    monkeypatch.setattr(
        "sase.finalizers.commit_execution.run_stitch_create",
        lambda *_a, **_k: StitchCommandResult(returncode=0, stdout="ok\n"),
    )
    resolve_and_persist_finalizer_plan(PromptDirectives(), artifacts_dir=str(artifacts))
    ensure_current_declaration(
        provider=object(),
        invoke_result=InvokeResult(content=PROVIDER_RESPONSE),
        model_tier="large",
        suppress_output=True,
        model_override=None,
        artifacts_dir=str(artifacts),
        options=None,
        original_prompt="test",
    )
    run_controller(artifacts)

    successor, _created = _patch_pipe_successor_setup(
        monkeypatch, tmp_path, artifacts, parent_name="agent-1"
    )
    inherit_calls: list[tuple[str, str]] = []

    def create(
        *_a: object,
        prev_artifacts_dir: str | None = None,
        **kwargs: Any,
    ) -> str:
        successor.mkdir(exist_ok=True)
        relationships = kwargs["relationships"]
        (successor / "agent_meta.json").write_text(
            json.dumps(
                {
                    "name": kwargs["agent_name_override"],
                    "staged_handoff_id": relationships["staged_handoff_id"],
                    "staged_successor_launch_id": relationships[
                        "staged_successor_launch_id"
                    ],
                }
            ),
            encoding="utf-8",
        )
        if prev_artifacts_dir:
            inherit_calls.append((prev_artifacts_dir, str(successor)))
            from sase.llm_provider.commit_finalizer_inheritance import (
                inherit_commit_finalizer_responsibility,
            )

            inherit_commit_finalizer_responsibility(
                parent_artifacts_dir=prev_artifacts_dir,
                child_artifacts_dir=str(successor),
                predecessor_name="agent-1",
                successor_name="agent-1--1",
                project_name="sase",
                parent_workspace_dir=str(repo),
                child_workspace_dir=str(repo),
                workspace_num=1,
            )
        return str(successor)

    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_handoff.create_followup_artifacts", create
    )

    ctx, state = make_continuation(tmp_path, artifacts)
    result = dispatch_completed_staged_handoff(
        str(artifacts), StagedInlineContinuation(ctx=ctx, state=state)
    )
    assert result is not None and result.adopted
    assert inherit_calls == [(str(artifacts), str(successor))]
    receipt = read_adoption_receipt(str(artifacts))
    assert receipt is not None
    assert receipt["refs"]["successor_artifacts_dir"] == str(successor)


def test_questions_turn_commits_primary_and_carries_linked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, linked, artifacts, _plan_file = prepare_dual_repo_env(tmp_path, monkeypatch)
    dirty = dual_dirty(repo, linked)
    _stage_questions(artifacts)
    calls: list[str] = []
    patch_dirty_for_settlement(monkeypatch, repo, dirty)
    monkeypatch.setattr(
        "sase.finalizers.commit_execution.run_stitch_create",
        named_stitch(artifacts, dirty, calls),
    )
    submit_repository_actions(artifacts, {0: "commit", 1: "carry"})
    run_controller(artifacts)
    assert calls == ["main"]

    member = tmp_path / "gate-member"
    member.mkdir()
    creation = _fake_creation(gate_state="pending", artifacts_dir=str(member))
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
        lambda **_kw: "/fake/chat",
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_gate.handle_gate_marker",
        lambda *_a, **_k: "gated",
    )

    ctx, state = make_continuation(tmp_path, artifacts)
    result = dispatch_completed_staged_handoff(
        str(artifacts), StagedInlineContinuation(ctx=ctx, state=state)
    )
    assert result is not None and result.adopted
    assert result.outcome == "gated"
    payload = json.loads(
        (artifacts / "commit_results.json").read_text(encoding="utf-8")
    )
    assert [item["cwd"] for item in payload] == [str(repo)]
    remaining = {item.path for item in dirty["repos"]}
    assert remaining == {str(linked)}
