"""Dispatcher settlement and staged gate adoption from persisted creator context."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import subprocess
from typing import Any

import pytest

from sase.agent.staged_handoff import (
    read_adoption_receipt,
    write_staged_handoff,
    write_staged_handoff_response,
)
from sase.axe.run_agent_exec import LoopState
from sase.axe.run_agent_exec_staged import (
    CARRIED_CUSTODY_META_KEY,
    StagedInlineContinuation,
    dispatch_completed_staged_handoff,
)
from sase.axe.run_agent_exec_staged_gate import handle_staged_gate_marker
from sase.gate_turn.staged_contract import prepare_staged_gate
from sase.gate_turn.transaction import GateTurnCreation
from sase.running_field import WorkspaceClaim, get_claimed_workspaces
from tests._axe_run_agent_exec_helpers import make_exec_ctx
from tests.gate_turn.test_staged_contract import _creator, _request, _write_sources
from tests.gate_turn.test_transaction_gate_intent import _creation_result, _record
from tests.test_staged_custody_adoption import (
    DIGEST_MAIN,
    _artifacts,
    _carry_evidence,
    _context,
    make_custody_continuation,
    _meta,
    _patch_common,
    _write_context_json,
    _write_meta,
    _write_result,
)
from tests.monitor._fixtures import write_project_file


PROVIDER_RESPONSE = "provider response that must survive adoption"


def _settled_gate_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, dict[str, Any]]:
    artifacts = _artifacts(tmp_path)
    record = _stage_gate(tmp_path, artifacts, monkeypatch)
    # ``write_staged_handoff`` admits the stage and may rewrite
    # ``finalizer_result.json``; settlement evidence must land after that.
    meta = _meta(artifacts)
    meta.update(
        {
            "pid": 99,
            "workspace_num": 2,
            "cl_name": "cl-1",
            "agent_session": "agent",
        }
    )
    _write_meta(artifacts, meta)
    _write_context_json(artifacts)
    _write_result(artifacts, evidence=[_carry_evidence("repo-1", DIGEST_MAIN)])
    (artifacts / "final_submission.json").write_text("{}", encoding="utf-8")
    _patch_common(
        monkeypatch,
        context=_context(kind="gate"),
        dirty_ids=["repo-1"],
        submission={"accepted_deferrals": []},
    )
    monkeypatch.setattr(
        "sase.finalizers.declaration_store.repository_obligation_id",
        lambda _repo: "repo-1",
    )
    return artifacts, record


def _stage_gate(
    tmp_path: Path, artifacts: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    _write_sources(tmp_path, monkeypatch)
    preparation = prepare_staged_gate(
        _request(request_id="staged-gate-1"),
        creator=_creator(str(artifacts)),
        artifacts_dir=str(artifacts),
        staged_id="aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
        created_at="2026-10-28T12:00:00Z",
    )
    assert preparation.record is not None
    write_staged_handoff(preparation.record, artifacts_dir=str(artifacts))
    write_staged_handoff_response(
        str(preparation.record["staged_id"]),
        PROVIDER_RESPONSE,
        artifacts_dir=str(artifacts),
    )
    return preparation.record


def _fake_creation(tmp_path: Path, *, artifacts_dir: str) -> GateTurnCreation:
    record = replace(
        _record(tmp_path), artifacts_dir=artifacts_dir, gate_id="staged-gate-1"
    )
    return GateTurnCreation(
        gate=_creation_result(tmp_path),
        record=record,
        project_file=str(tmp_path / "proj.sase"),
        claim_move=None,
        cl_name=None,
    )


def test_unsatisfied_finalizers_do_not_publish_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_AGENT", "1")
    artifacts, _staged = _settled_gate_artifacts(tmp_path, monkeypatch)
    del _staged
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_dispatch.finalizer_settlement_refusal",
        lambda *_args, **_kwargs: "finalizer controller did not settle successfully",
    )
    published: list[str] = []
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_gate.publish_staged_gate",
        lambda *_a, **_k: published.append("published"),
    )
    continuation = make_custody_continuation(tmp_path, artifacts)

    result = dispatch_completed_staged_handoff(str(artifacts), continuation)

    assert result is not None and not result.adopted
    assert published == []
    receipt = read_adoption_receipt(str(artifacts))
    assert receipt is not None and receipt["outcome"] == "handoff_not_adopted"


def test_failed_staged_adoption_pins_dirty_origin_before_writing_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_AGENT", "1")
    artifacts, staged = _settled_gate_artifacts(tmp_path, monkeypatch)
    workspace = tmp_path / "claimed-workspace"
    workspace.mkdir()
    subprocess.run(["git", "-C", str(workspace), "init", "-q"], check=True)
    subprocess.run(
        ["git", "-C", str(workspace), "config", "user.name", "Test"], check=True
    )
    subprocess.run(
        ["git", "-C", str(workspace), "config", "user.email", "test@example.com"],
        check=True,
    )
    source = workspace / "source.txt"
    source.write_text("baseline\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(workspace), "add", "source.txt"], check=True)
    subprocess.run(
        ["git", "-C", str(workspace), "commit", "-qm", "baseline"], check=True
    )
    from sase.llm_provider.commit_finalizer_baseline import capture_dirty_baseline

    meta = _meta(artifacts)
    meta.update(
        {
            "pid": 99,
            "workspace_num": 2,
            "workspace_dir": str(workspace),
            "cl_name": "feature",
            "workflow_name": "run",
            "agent_session": "agent",
        }
    )
    _write_meta(artifacts, meta)
    capture_dirty_baseline(str(workspace), str(artifacts))
    source.write_text("carried work must survive\n", encoding="utf-8")
    linked = tmp_path / "linked-widget"
    linked.mkdir()
    subprocess.run(["git", "-C", str(linked), "init", "-q"], check=True)
    subprocess.run(
        ["git", "-C", str(linked), "config", "user.name", "Test"], check=True
    )
    subprocess.run(
        ["git", "-C", str(linked), "config", "user.email", "test@example.com"],
        check=True,
    )
    linked_source = linked / "linked.txt"
    linked_source.write_text("linked baseline\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(linked), "add", "linked.txt"], check=True)
    subprocess.run(["git", "-C", str(linked), "commit", "-qm", "baseline"], check=True)
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    from sase._linked_repo_markers import record_opened_external_repo

    record_opened_external_repo(
        "widget",
        str(linked),
        reason="staged work touched the linked checkout",
        opened_at="2026-10-31T12:00:00Z",
    )
    linked_source.write_text("linked carried work\n", encoding="utf-8")
    project_file = write_project_file(
        "proj",
        workspace_dir=str(workspace),
        running_claims=[
            WorkspaceClaim(
                2,
                "run",
                "feature",
                pid=99,
                artifacts_timestamp=artifacts.name,
            )
        ],
    )
    monkeypatch.setenv("SASE_AGENT_PROJECT_FILE", project_file)
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_dispatch.finalizer_settlement_refusal",
        lambda *_args, **_kwargs: "finalizer controller did not settle successfully",
    )

    result = dispatch_completed_staged_handoff(
        str(artifacts), make_custody_continuation(tmp_path, artifacts)
    )

    assert result is not None and not result.adopted
    assert staged["staged_id"] == read_adoption_receipt(str(artifacts))["staged_id"]
    assert source.read_text(encoding="utf-8") == "carried work must survive\n"
    claims = get_claimed_workspaces(project_file)
    assert len(claims) == 1 and claims[0].pinned
    retention = json.loads(
        (artifacts / "diagnostics" / "workspace_retention.json").read_text(
            encoding="utf-8"
        )
    )
    assert retention["disposition"] == "retain"
    assert retention["staged_id"] == staged["staged_id"]
    assert "external:widget" in retention["affected_repo_ids"]


def test_successful_settlement_publishes_once_and_records_gate_refs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_AGENT", "1")
    artifacts, record = _settled_gate_artifacts(tmp_path, monkeypatch)
    member = tmp_path / "gate-member"
    member.mkdir()
    (member / "agent_meta.json").write_text("{}", encoding="utf-8")
    creation = _fake_creation(tmp_path, artifacts_dir=str(member))
    publishes: list[str] = []
    persist_flags: list[bool] = []

    def publish(*_a: object, **_k: object) -> GateTurnCreation:
        publishes.append("once")
        return creation

    def fake_handle(
        _data: object,
        _ctx: object,
        _state: object,
        **kwargs: object,
    ) -> str:
        assert "persist_chat" not in kwargs
        persist_flags.append(False)
        return "gated"

    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_gate.publish_staged_gate", publish
    )
    monkeypatch.setattr("sase.axe.run_agent_exec_gate.handle_gate_marker", fake_handle)
    monkeypatch.delenv("SASE_AGENT_NAME", raising=False)
    continuation = make_custody_continuation(tmp_path, artifacts)

    first = dispatch_completed_staged_handoff(str(artifacts), continuation)
    second = dispatch_completed_staged_handoff(str(artifacts), continuation)

    assert first is not None and first.adopted and first.outcome == "gated"
    assert second is not None and second.already_adopted
    assert publishes == ["once"]
    assert persist_flags == [False]
    receipt = read_adoption_receipt(str(artifacts))
    assert receipt is not None and receipt["outcome"] == "adopted"
    assert receipt["refs"]["gate_id"] == "staged-gate-1"
    assert receipt["refs"]["member_artifacts_dir"] == str(member)
    assert receipt["refs"]["loop_outcome"] == "gated"
    meta = json.loads((artifacts / "agent_meta.json").read_text(encoding="utf-8"))
    assert meta[CARRIED_CUSTODY_META_KEY][0]["carried_to"] == str(member)
    assert record["kind"] == "gate"


def test_publication_failure_writes_held_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_AGENT", "1")
    artifacts, _staged = _settled_gate_artifacts(tmp_path, monkeypatch)
    del _staged

    def boom(*_a: object, **_k: object) -> object:
        raise RuntimeError("bundle write failed")

    monkeypatch.setattr("sase.axe.run_agent_exec_staged_gate.publish_staged_gate", boom)
    continuation = make_custody_continuation(tmp_path, artifacts)

    with pytest.raises(RuntimeError, match="bundle write failed"):
        dispatch_completed_staged_handoff(str(artifacts), continuation)

    receipt = read_adoption_receipt(str(artifacts))
    assert receipt is not None and receipt["outcome"] == "handoff_not_adopted"
    assert "bundle write failed" in str(receipt.get("reason"))


def test_handle_gate_marker_does_not_write_synthetic_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "20261028120000"
    artifacts.mkdir()
    (artifacts / "agent_meta.json").write_text(
        json.dumps({"name": "agent"}), encoding="utf-8"
    )
    member = tmp_path / "member"
    member.mkdir()
    (member / "agent_meta.json").write_text("{}", encoding="utf-8")
    creation = _fake_creation(tmp_path, artifacts_dir=str(member))
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_gate.publish_staged_gate",
        lambda *_a, **_k: creation,
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_gate.normalize_handoff_interruption_state",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_gate.finalize_handoff_artifacts_as_completed",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_gate.update_meta_field",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr("sase.axe.run_agent_exec_gate.reset_killed", lambda: None)
    saved: list[str] = []
    ctx = replace(
        make_exec_ctx(tmp_path, is_home_mode=False),
        artifacts_dir=str(artifacts),
        agent_name="agent",
    )
    state = LoopState(
        current_prompt="p",
        current_role_suffix="",
        current_artifacts_dir=str(artifacts),
        loop_outcome="completed",
        sdd_spec_path=None,
        original_prompt="p",
    )
    adopted = handle_staged_gate_marker(
        {
            "staged_id": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
            "kind": "gate",
            "successor_workspace": "inherit",
            "payload": {"request_id": "staged-gate-1"},
        },
        ctx,
        StagedInlineContinuation(ctx=ctx, state=state),
        provider_response=PROVIDER_RESPONSE,
    )
    assert adopted.outcome == "gated"
    assert saved == []
    assert adopted.member_artifacts_dir == str(member)
    assert adopted.retains_workspace is True


def _write_gate_starter(artifacts: Path, *, name: str = "agent") -> None:
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / "agent_meta.json").write_text(
        json.dumps({"name": name}), encoding="utf-8"
    )


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _local_ref_path(artifacts: Path, ref: str) -> Path:
    assert ref.startswith("local:")
    return artifacts / ref[len("local:") :].lstrip("/")


def test_staged_gate_adoption_publishes_starter_continuation_node(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "20261028120000"
    _write_gate_starter(artifacts)
    member = tmp_path / "member"
    member.mkdir()
    (member / "agent_meta.json").write_text("{}", encoding="utf-8")
    creation = _fake_creation(tmp_path, artifacts_dir=str(member))
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_gate.publish_staged_gate",
        lambda *_a, **_k: creation,
    )
    ctx = replace(
        make_exec_ctx(tmp_path, is_home_mode=False),
        artifacts_dir=str(artifacts),
        agent_name="agent",
    )
    state = LoopState(
        current_prompt="starter prompt",
        current_role_suffix="",
        current_artifacts_dir=str(artifacts),
        loop_outcome="completed",
        sdd_spec_path=None,
        original_prompt="starter prompt",
    )
    adopted = handle_staged_gate_marker(
        {
            "staged_id": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
            "kind": "gate",
            "successor_workspace": "inherit",
            "payload": {"request_id": "staged-gate-1"},
        },
        ctx,
        StagedInlineContinuation(ctx=ctx, state=state),
        provider_response=PROVIDER_RESPONSE,
    )
    assert adopted.outcome == "gated"
    manifest_path = artifacts / "continuation" / "manifest.json"
    assert manifest_path.exists()
    manifest = _read_json(manifest_path)
    node_files = list((artifacts / "continuation" / "nodes").glob("*.json"))
    assert len(node_files) == 1
    node = _read_json(node_files[0])
    assert node["node_id"] == manifest["node_id"]
    assert manifest["handoff_checkpoint_ref"]
    checkpoint = _read_json(
        _local_ref_path(artifacts, manifest["handoff_checkpoint_ref"])
    )
    assert checkpoint["kind"] == "gate_handoff"
    assert checkpoint["payload"]["gate_id"] == adopted.gate_id
    delta = _read_json(_local_ref_path(artifacts, manifest["agent_delta_ref"]))
    assert manifest.get("final_response_ref")
    final_text = _local_ref_path(artifacts, manifest["final_response_ref"]).read_text(
        encoding="utf-8"
    )
    assert final_text == PROVIDER_RESPONSE
    assert delta.get("final_response_ref") == manifest["final_response_ref"]
    member_meta = _read_json(member / "agent_meta.json")
    assert member_meta["continuation_parent_node_ids"] == [manifest["node_id"]]
    assert member_meta["continuation_parent_node_id"] == manifest["node_id"]
    starter_meta = _read_json(artifacts / "agent_meta.json")
    assert starter_meta["continuation_node_ref"] == manifest["node_ref"]
    # No synthetic chat summary is written by the gate path.
    assert not (artifacts / "chat.md").exists()


def test_staged_gate_adoption_reuses_node_on_second_adoption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "20261028120000"
    _write_gate_starter(artifacts)
    member = tmp_path / "member"
    member.mkdir()
    (member / "agent_meta.json").write_text("{}", encoding="utf-8")
    creation = _fake_creation(tmp_path, artifacts_dir=str(member))
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_gate.publish_staged_gate",
        lambda *_a, **_k: creation,
    )
    ctx = replace(
        make_exec_ctx(tmp_path, is_home_mode=False),
        artifacts_dir=str(artifacts),
        agent_name="agent",
    )
    state = LoopState(
        current_prompt="starter prompt",
        current_role_suffix="",
        current_artifacts_dir=str(artifacts),
        loop_outcome="completed",
        sdd_spec_path=None,
        original_prompt="starter prompt",
    )
    first = handle_staged_gate_marker(
        {
            "staged_id": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
            "kind": "gate",
            "successor_workspace": "inherit",
            "payload": {"request_id": "staged-gate-1"},
        },
        ctx,
        StagedInlineContinuation(ctx=ctx, state=state),
        provider_response=PROVIDER_RESPONSE,
    )
    first_manifest = _read_json(artifacts / "continuation" / "manifest.json")
    second = handle_staged_gate_marker(
        {
            "staged_id": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
            "kind": "gate",
            "successor_workspace": "inherit",
            "payload": {"request_id": "staged-gate-1"},
        },
        ctx,
        StagedInlineContinuation(ctx=ctx, state=state),
        provider_response=PROVIDER_RESPONSE,
    )
    second_manifest = _read_json(artifacts / "continuation" / "manifest.json")
    assert first.gate_id == second.gate_id
    assert first_manifest["node_id"] == second_manifest["node_id"]
    assert len(list((artifacts / "continuation" / "nodes").glob("*.json"))) == 1


def test_gate_marker_best_effort_on_persist_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.axe.run_agent_exec_gate import handle_gate_marker

    artifacts = tmp_path / "20261028120000"
    _write_gate_starter(artifacts)
    member = tmp_path / "member"
    member.mkdir()
    (member / "agent_meta.json").write_text("{}", encoding="utf-8")
    ctx = replace(
        make_exec_ctx(tmp_path, is_home_mode=False),
        artifacts_dir=str(artifacts),
        agent_name="agent",
    )
    state = LoopState(
        current_prompt="starter prompt",
        current_role_suffix="",
        current_artifacts_dir=str(artifacts),
        loop_outcome="completed",
        sdd_spec_path=None,
        original_prompt="starter prompt",
    )

    def _boom(*_a: object, **_k: object) -> object:
        raise RuntimeError("persist failed")

    monkeypatch.setattr(
        "sase.continuation_capture.agent_delta.persist_agent_delta", _boom
    )
    outcome = handle_gate_marker(
        {
            "gate_id": "gate-best-effort",
            "member_artifacts_dir": str(member),
            "member_agent_name": "agent--gate",
            "kind": "sudo",
        },
        ctx,
        state,
        response=PROVIDER_RESPONSE,
    )
    assert outcome == "gated"
    errors_path = artifacts / "continuation" / "capture_errors.jsonl"
    assert errors_path.exists()
    assert "persist failed" in errors_path.read_text(encoding="utf-8")
