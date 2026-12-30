"""Detached approval recovery, with real gate transactions in an isolated project."""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from sase.agent._staged_handoff_approval import (
    STAGED_APPROVAL_CONTEXT_FILENAME,
    ensure_staged_approval_context_locked,
)
from sase.agent.staged_handoff import (
    STAGED_HANDOFF_FILENAME,
    STAGED_HANDOFF_RESPONSE_FILENAME,
    STAGED_HANDOFF_RECEIPT_FILENAME,
    STAGED_SUCCESSOR_FILENAME,
    build_plan_staged_record,
    build_questions_staged_record,
)
from sase.agent.staged_handoff_evidence import (
    handoff_effect_started,
    repairable_handoff,
)
from sase.axe.run_agent_exec_staged_recovery import recover_staged_handoff
from sase.axe.run_agent_exec_staged import StagedInlineContinuation
from sase.axe.run_agent_exec_types import AgentExecContext, LoopState
from sase.axe.staged_handoff_notifications import held_handoff_remedy
from sase.core.paths import sase_projects_dir
from sase.main.qa_markdown import QARound
from sase.plan_approval_receipts import receipt_path_for
from tests._agent_auto_restart_healer_helpers import (
    healer_quiet_notifications as healer_quiet_notifications,
    healer_tmp_home as healer_tmp_home,
)
from tests._held_handoff_helpers import (
    DEAD_PID,
    STAGED_ID,
    held_origin,
    read_json,
    write_json,
    write_receipt,
    settle_finalizers,
)
from tests.test_agent_auto_restart_readopt import _heal, _Recovery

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


@pytest.fixture
def project(tmp_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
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


def _hold(project: Path, kind: str = "plan", number: int = 0) -> Path:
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


@pytest.mark.parametrize("kind", ["plan", "questions"])
def test_reopen_after_crash(
    project: Path, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin = _hold(project, kind)
    monkeypatch.setenv("SASE_AGENT_ROOT_TIMESTAMP", "another-run")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(project.parent / "elsewhere"))
    assert repairable_handoff(origin, read_json(origin / "done.json"))
    assert "readopt" in str(held_handoff_remedy(str(origin)))
    with monkeypatch.context() as patch:
        patch.setattr(
            "sase.axe.run_agent_exec_staged_recovery_adopt.write_adopted_locked",
            MagicMock(side_effect=OSError("interrupted")),
        )
        interrupted = recover_staged_handoff(str(origin), mode="explicit")
    assert "interrupted" in str(interrupted.reason), interrupted
    assert handoff_effect_started(origin, STAGED_ID)
    meta = read_json(origin / "agent_meta.json")
    node = meta["continuation_node_id"]
    chat = Path(meta["chat_path"]).expanduser()
    written = chat.stat().st_mtime_ns
    assert "Review my changes" in chat.read_text()
    assert "The turn's own answer." in chat.read_text()
    assert read_json(origin / "done.json")["outcome"] == "failed"
    gate_dir = next(
        p.parent
        for p in project.rglob("agent_meta.json")
        if read_json(p).get("gate_kind")
    )
    gate = read_json(gate_dir / "agent_meta.json")
    assert gate["gate_creator_agent"] == NAME
    assert gate["gate_state"] == "pending"
    assert gate["launch_bead_id"] == "proj-1"
    assert gate["continuation_parent_node_id"] == node
    assert gate["parent_timestamp"] == origin.name
    bundle = Path(gate["gate_bundle_path"])
    request = read_json(bundle / "request.json")
    assert (
        request["payload"]["timestamp"]
        == read_json(origin / STAGED_APPROVAL_CONTEXT_FILENAME)["request_timestamp"]
    )
    assert request["producer"]["agent_name" if kind == "plan" else "agent"] == NAME
    assert request["presentation"]["action_data"]["asker_policy_digest"] == "test-rank"
    assert not (bundle / "response.json").exists()
    context_key = (
        "plan_gate_turn_current_prompt_path"
        if kind == "plan"
        else "question_base_prompt_path"
    )
    Path(gate.pop(context_key)).unlink()
    write_json(gate_dir / "agent_meta.json", gate)
    result = recover_staged_handoff(
        str(origin), mode="repaired", expected_staged_id=STAGED_ID
    )
    assert result.adopted, result
    assert result.destination == {
        "gate_id": STAGED_ID,
        "member_artifacts_dir": str(gate_dir),
    }
    assert read_json(origin / "agent_meta.json")["continuation_node_id"] == node
    assert chat.stat().st_mtime_ns == written
    gate = read_json(gate_dir / "agent_meta.json")
    assert Path(gate[context_key]).read_text() == (
        "Review my changes" if kind == "plan" else "Initial question"
    )
    assert recover_staged_handoff(str(origin), mode="explicit").already_adopted
    assert (
        len(
            [
                p
                for p in project.rglob("agent_meta.json")
                if read_json(p).get("gate_kind")
            ]
        )
        == 1
    )


@pytest.mark.parametrize(
    "problem",
    [
        "alive",
        "unknown",
        "unsettled",
        "canceled",
        "successor",
        "missing",
        "response",
        "partial",
        "wrong_member",
        "stamp",
        "store",
        "receipt",
        "invalid_receipt",
        "claim",
        "killed",
    ],
)
def test_unsafe_recovery_holds(
    project: Path, problem: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin = _hold(project, number=int(problem == "claim"))
    plan = project / "202612" / "saved.md"
    if problem in ("alive", "unknown", "killed"):
        meta = read_json(origin / "agent_meta.json")
        if problem == "killed":
            meta["handoff_protocol"] = "killed"
        else:
            meta["pid"] = os.getpid() if problem == "alive" else None
        write_json(origin / "agent_meta.json", meta)
    elif problem == "unsettled":
        (origin / "finalizer_result.json").unlink()
    elif problem == "canceled":
        monkeypatch.setattr(
            "sase.axe.run_agent_exec_staged_recovery.canceled_start",
            lambda _: MagicMock(reason="canceled"),
        )
    elif problem == "successor":
        (origin / STAGED_SUCCESSOR_FILENAME).write_text("bad")
    elif problem == "response":
        (origin / STAGED_HANDOFF_RESPONSE_FILENAME).unlink()
    elif problem == "partial":
        path = origin / STAGED_HANDOFF_RESPONSE_FILENAME
        write_json(path, {**read_json(path), "partial": True})
    elif problem == "missing":
        (origin / STAGED_APPROVAL_CONTEXT_FILENAME).unlink()
    elif problem == "wrong_member":
        snapshot = read_json(origin / STAGED_APPROVAL_CONTEXT_FILENAME)
        snapshot["creator"]["agent_name"] = "somebody"
        write_json(origin / STAGED_APPROVAL_CONTEXT_FILENAME, snapshot)
    elif problem == "stamp":
        plan.write_text(PLAN.replace("tier: tale", "tier: tale\ndecided_by: reviewer"))
    elif problem == "store":
        store = project.parents[1] / "plans-store" / "202612"
        store.mkdir()
        (store / plan.name).write_text(PLAN)
    elif problem in ("receipt", "invalid_receipt"):
        write_json(
            receipt_path_for(plan),
            {"plan_path": str(plan), "approved_at": "2026-12-29", "action": "approve"}
            if problem == "receipt"
            else {},
        )
    elif problem == "claim":
        with (project / "proj.sase").open("a") as stream:
            stream.write("RUNNING:\n  #1 | ace-run | 123 | work | 20261226141111\n")
    before = read_json(origin / STAGED_HANDOFF_RECEIPT_FILENAME)
    result = recover_staged_handoff(str(origin), mode="explicit")
    assert not result.adopted
    assert read_json(origin / STAGED_HANDOFF_RECEIPT_FILENAME) == before
    assert not read_json(origin / "agent_meta.json").get("gate_id")
    remedy = str(held_handoff_remedy(str(origin)))
    if problem in ("missing", "response"):
        assert f"sase plan approve {plan}" in remedy
    if problem in (
        "stamp",
        "store",
        "receipt",
        "unsettled",
        "killed",
        "successor",
        "invalid_receipt",
    ):
        assert "readopt" not in remedy and "plan approve" not in remedy


@pytest.mark.parametrize("signature", [False, True])
def test_healer_reopens_only_the_gate(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    quiet_notifications: dict[str, list],
    signature: bool,
) -> None:
    origin = _hold(project)
    if signature:
        _record_argument_error(origin, monkeypatch)
    outcome = _heal(
        origin,
        _Recovery(
            lambda path: recover_staged_handoff(
                str(path), mode="repaired", expected_staged_id=STAGED_ID
            )
        ),
    )
    assert outcome.action == "readopted", outcome
    assert (
        read_json(origin / STAGED_HANDOFF_RECEIPT_FILENAME)["refs"]["gate_id"]
        == STAGED_ID
    )
    assert read_json(origin / "done.json")["outcome"] == "failed"


def _record_argument_error(origin: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sase.axe.run_agent_runner_errors import record_runner_error
    from sase.axe.run_agent_runner_finalize import write_error_done_marker
    from sase.notification_gates.models import GateError
    from tests.axe._test_runner_failure_facts_done import _error_context
    from sase.axe import source_skew

    monkeypatch.setattr(
        source_skew, "_source_revision_changed", lambda: ("before", "after")
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_runner_errors.current_lifecycle_phase", lambda: "handoff"
    )
    marker = MagicMock()
    monkeypatch.setattr("sase.axe.run_agent_runner_errors.drop_doorbell", marker)
    try:
        try:
            # Use a managed file as the actual innermost frame.
            exec(
                compile(
                    "def validate_memory_read_path(): pass\nvalidate_memory_read_path(allow_core=True)",
                    str(source_skew.__file__),
                    "exec",
                ),
                {},
            )
        except TypeError as exc:
            raise GateError(
                "decision-payload-failed",
                "plan",
                f"plan decisions failed to resolve: {exc}",
            ) from exc
    except GateError as exc:
        error, tb = record_runner_error(
            exc,
            context=dataclasses.replace(
                _error_context(origin),
                agent_name=NAME,
                workspace_dir=read_json(origin / "agent_meta.json")["workspace_dir"],
            ),
            agent_kills=MagicMock(),
            message_prefix="error",
            auto_restart_enabled=True,
            write_error_done_marker=write_error_done_marker,
        )
    marker.assert_called_once()
    done = read_json(origin / "done.json")
    assert done["error"] == error and done["traceback"] == tb
    assert (
        "allow_core" in error
        and "arguments" in done["failure_facts"]["code_swap_explanation"]
    )
    write_receipt(origin, reason=f"staged plan adoption failed: {error}")


def test_operator_and_healer_share_one_publication(project: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    origin = _hold(project)
    ready = Barrier(2)

    def adopt(mode: str) -> Any:
        ready.wait(timeout=10)
        return recover_staged_handoff(
            str(origin), mode=mode, expected_staged_id=STAGED_ID
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(adopt, ("explicit", "repaired")))
    operator, healer = results
    assert operator.adopted
    # Unattended recovery deliberately defers on lock contention.
    if not healer.adopted:
        assert healer.reason == "another caller owns the staged adoption lock"
        healer = recover_staged_handoff(
            str(origin), mode="repaired", expected_staged_id=STAGED_ID
        )
    assert healer.adopted and operator.already_adopted != healer.already_adopted
    assert operator.destination == healer.destination
    assert (
        len(
            [
                p
                for p in project.rglob("agent_meta.json")
                if read_json(p).get("gate_kind") == "plan"
            ]
        )
        == 1
    )


@pytest.mark.parametrize("kind", ["plan", "questions"])
def test_reuse_refuses_answered_gate(project: Path, kind: str) -> None:
    origin = _hold(project, kind)
    held = read_json(origin / STAGED_HANDOFF_RECEIPT_FILENAME)
    result = recover_staged_handoff(str(origin), mode="explicit")
    assert result.adopted and result.destination, result
    gate = read_json(
        Path(result.destination["member_artifacts_dir"]) / "agent_meta.json"
    )
    write_json(origin / STAGED_HANDOFF_RECEIPT_FILENAME, held)
    write_json(Path(gate["gate_bundle_path"]) / "response.json", {})
    assert not recover_staged_handoff(str(origin), mode="explicit").adopted
    assert "existing gate" in str(held_handoff_remedy(str(origin)))
    assert read_json(origin / STAGED_HANDOFF_RECEIPT_FILENAME) == held


@pytest.mark.parametrize(
    "ownership", ["original", "released", "dirty", "unknown", "reused", "busy"]
)
def test_recover_numbered_workspace(
    project: Path, monkeypatch: pytest.MonkeyPatch, ownership: str
) -> None:
    from sase.running_field import (
        claim_workspace,
        release_workspace,
        get_claimed_workspaces,
    )

    origin = _hold(project, number=1)
    monkeypatch.setattr(
        "sase.workspace_provider.lookup.peek_workspace_checkout_dir",
        lambda *a: project / "workspace",
    )
    vcs = MagicMock()
    vcs.has_local_changes.return_value = (True, "false")
    monkeypatch.setattr("sase.vcs_provider.get_vcs_provider", lambda _: vcs)
    args = (str(project / "proj.sase"), 1, "ace-run")
    assert claim_workspace(
        *args, DEAD_PID, cl_name="work", artifacts_timestamp=ROOT, pinned=True
    ).success
    if ownership != "original":
        assert release_workspace(
            *args, "work", expected_pid=DEAD_PID, artifacts_timestamp=ROOT
        ).success
    if ownership == "dirty":
        vcs.has_local_changes.return_value = (True, "true")
    if ownership == "unknown":
        vcs.has_local_changes.return_value = (False, "status failed")
    if ownership in ("reused", "busy"):
        # Even a PID reused by a different turn is a different owner.
        other = "20261226141600"
        assert claim_workspace(
            *args, DEAD_PID, cl_name="work", artifacts_timestamp=other, pinned=True
        ).success
        if ownership == "reused":
            assert release_workspace(
                *args, "work", expected_pid=DEAD_PID, artifacts_timestamp=other
            ).success
    before = get_claimed_workspaces(args[0])
    result = recover_staged_handoff(str(origin), mode="explicit")
    if ownership not in ("original", "released"):
        assert not result.adopted
        assert get_claimed_workspaces(args[0]) == before
        assert not read_json(origin / "agent_meta.json").get("gate_id")
        return
    assert result.adopted and result.destination, result
    member = Path(result.destination["member_artifacts_dir"])
    gate = read_json(member / "agent_meta.json")
    assert gate["gate_strict_workspace"] is True
    claims = get_claimed_workspaces(args[0])
    assert len(claims) == 1 and claims[0].artifacts_timestamp == member.name


@pytest.mark.parametrize("action", ["approve", "feedback", "submit"])
def test_followup_uses_origin(
    project: Path, action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.gate_turn import followup
    from sase.gate_turn.followup_policy import resolve_gate_followup

    origin = _hold(project, "questions" if action == "submit" else "plan")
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


@pytest.mark.parametrize("already_reported", [True, False])
def test_probe_cannot_prove_call_signature(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    quiet_notifications: dict[str, list],
    already_reported: bool,
) -> None:
    origin = _hold(project)
    _record_argument_error(origin, monkeypatch)
    if already_reported:
        done = read_json(origin / "done.json")
        done.pop("recovery", None)
        write_json(origin / "done.json", done)

    def fails_again(_path: Path) -> Any:
        raise TypeError(
            "validate_memory_read_path() got an unexpected keyword argument 'allow_core'"
        )

    recovery = _Recovery(fails_again)
    assert _heal(origin, recovery).action == "declined"
    assert _heal(origin, recovery).action == "declined"
    assert len(recovery.calls) == 1
    assert not quiet_notifications["relaunch"]
    notices = quiet_notifications["escalation"] + quiet_notifications["resurface"]
    assert len(notices) == (0 if already_reported else 1)
    if notices:
        assert "readopt" in str(notices) and "arguments" in str(notices)


@pytest.mark.parametrize("decision", ["handled", "open", "unreadable"])
def test_pending_store_evidence(
    project: Path, monkeypatch: pytest.MonkeyPatch, decision: str
) -> None:
    origin = _hold(project)
    plan = project / "202612" / "saved.md"

    def history(**kw: Any) -> dict[str, Any]:
        if decision == "unreadable":
            raise OSError("history unavailable")
        return {
            "actions": {
                "other": {
                    "state": "already_handled" if decision == "handled" else "pending",
                    "handled_action": "approve" if decision == "handled" else None,
                    "action_data": {
                        "original_plan_file": str(plan),
                        "session_id": "other",
                    },
                }
            }
        }

    monkeypatch.setattr(
        "sase.notifications.pending_actions.read_pending_action_store", history
    )
    assert not recover_staged_handoff(str(origin), mode="explicit").adopted
    remedy = str(held_handoff_remedy(str(origin)))
    assert "readopt" not in remedy and "plan approve" not in remedy
    if decision == "open":
        assert "other" in remedy


def test_concurrent_direct_approval_wins(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from sase.agent import held_plan
    from sase.main import plan_direct_approval_run

    origin = _hold(project)
    archive = project / "202612" / "saved.md"
    waiting = Event()
    lock = held_plan.approval_lock

    def locked(plan: Path) -> Any:
        waiting.set()
        return lock(plan)

    def approve(plan: Any, path: Path) -> None:
        monkeypatch.setattr(held_plan, "approval_lock", locked)
        attempts.append(
            pool.submit(recover_staged_handoff, str(origin), mode="explicit")
        )
        assert waiting.wait(timeout=10)
        path.write_text(PLAN.replace("tier: tale", "tier: tale\ndecided_by: reviewer"))
        assert not attempts[0].done()

    attempts: list[Any] = []
    monkeypatch.delenv("SASE_AGENT", raising=False)
    monkeypatch.setattr(plan_direct_approval_run, "_approve_locked", approve)
    with ThreadPoolExecutor(max_workers=1) as pool:
        plan_direct_approval_run.execute_direct_approval(
            MagicMock(source_path=archive, gate=None)
        )
    result = attempts[0].result()
    assert not result.adopted and "reviewer" in str(result.reason)


def test_cancel_cannot_be_acknowledged_by_cli(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agents import cli_readopt

    origin = _hold(project)
    accept = MagicMock()
    monkeypatch.setattr(cli_readopt, "_resolve_origin", lambda _: (str(origin), None))
    monkeypatch.setattr(cli_readopt, "accept_canceled_bead", accept)
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_recovery.canceled_start",
        lambda _: MagicMock(reason="canceled"),
    )
    assert cli_readopt.handle_agent_readopt(MagicMock(agent=NAME, json=True)) == 1
    accept.assert_not_called()


def test_memory_decisions_use_saved_workspace(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.memory import selector

    origin = _hold(project)
    archive = project / "202612" / "saved.md"
    archive.write_text(
        PLAN.replace(
            "size: small",
            """size: small
decisions:
  note:
    ask: Save this convention?
    memory: [example.md]
    default: false""",
        )
    )
    resolve = MagicMock(wraps=selector.resolve_memory_selector_batch)
    monkeypatch.setattr(selector, "resolve_memory_selector_batch", resolve)
    result = recover_staged_handoff(str(origin), mode="explicit")
    assert result.adopted, result
    assert resolve.called
    assert all(
        call.kwargs.get("project_root") == project / "workspace"
        for call in resolve.call_args_list
    )


def test_question_followup_keeps_previous_answers(project: Path) -> None:
    from sase.question_gate_turn.followup import question_next_action
    from sase.question_gate_turn.rounds import question_rounds

    origin = _hold(project, "questions")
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


@pytest.mark.parametrize("invalid", [True, False])
def test_bare_origin_validated_before_promotion(project: Path, invalid: bool) -> None:
    origin = _hold(project, "questions")
    meta = read_json(origin / "agent_meta.json")
    meta.pop("agent_session")
    meta.pop("role_suffix")
    meta["name"] = "single"
    write_json(origin / "agent_meta.json", meta)
    snapshot = read_json(origin / STAGED_APPROVAL_CONTEXT_FILENAME)
    snapshot["creator"].update(agent_name="single", agent_root_timestamp=origin.name)
    snapshot["execution"].update(
        agent_name="single",
        artifacts_dir=str(origin),
        timestamp=origin.name,
        artifacts_timestamp=origin.name,
    )
    snapshot["execution"]["current_role_suffix"] = ""
    if invalid:
        snapshot["execution"]["original_prompt"] = None
    write_json(origin / STAGED_APPROVAL_CONTEXT_FILENAME, snapshot)
    result = recover_staged_handoff(str(origin), mode="explicit")
    if invalid:
        assert not result.adopted
        assert read_json(origin / "agent_meta.json") == meta
    else:
        assert result.adopted, result
        assert read_json(origin / "agent_meta.json")["agent_session"] == "single"
        assert handoff_effect_started(origin, STAGED_ID)


def test_epic_recovery_and_manual_fallback(project: Path) -> None:
    from tests.test_bead.cli_work_from_plan_helpers import EPIC_PLAN

    origin = _hold(project)
    archive = project / "202612" / "saved.md"
    archive.write_text(EPIC_PLAN)
    snapshot = origin / STAGED_APPROVAL_CONTEXT_FILENAME
    saved = read_json(snapshot)
    snapshot.unlink()
    hint = str(held_handoff_remedy(str(origin)))
    assert f"sase bead work {archive}" in hint and "defaults" in hint
    write_json(snapshot, saved)
    result = recover_staged_handoff(str(origin), mode="explicit")
    assert result.adopted and result.destination, result
    meta = read_json(
        Path(result.destination["member_artifacts_dir"]) / "agent_meta.json"
    )
    assert meta["gate_kind"] == "epic_plan" and meta["gate_state"] == "pending"
