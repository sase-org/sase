"""Detached approval recovery, with real gate transactions in an isolated project."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from sase.agent._staged_handoff_approval import STAGED_APPROVAL_CONTEXT_FILENAME
from sase.agent.staged_handoff_evidence import (
    handoff_effect_started,
    repairable_handoff,
)
from sase.axe.run_agent_exec_staged_recovery import recover_staged_handoff
from sase.axe.staged_handoff_notifications import held_handoff_remedy
from tests._agent_auto_restart_healer_helpers import healer_tmp_home as healer_tmp_home
from tests._held_approval_recovery_helpers import (
    NAME,
    PLAN,
    ROOT,
    held_approval_project as held_approval_project,
    hold_approval,
)
from tests._held_handoff_helpers import DEAD_PID, STAGED_ID, read_json, write_json


@pytest.mark.parametrize("kind", ["plan", "questions"])
def test_reopen_after_crash(
    project: Path, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin = hold_approval(project, kind)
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
    "ownership", ["original", "released", "dirty", "unknown", "reused", "busy"]
)
def test_recover_numbered_workspace(
    project: Path, monkeypatch: pytest.MonkeyPatch, ownership: str
) -> None:
    from sase.running_field import (
        claim_workspace,
        get_claimed_workspaces,
        release_workspace,
    )

    origin = hold_approval(project, number=1)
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


def test_memory_decisions_use_saved_workspace(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.memory import selector

    origin = hold_approval(project)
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


@pytest.mark.parametrize("invalid", [True, False])
def test_bare_origin_validated_before_promotion(project: Path, invalid: bool) -> None:
    origin = hold_approval(project, "questions")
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

    origin = hold_approval(project)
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
