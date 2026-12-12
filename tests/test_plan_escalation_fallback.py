"""Adoption fallback from a failed plan escalation launch to the original plan."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from sase.agent.escalation_adopt import (
    _plan_draft_from_escalation_payload,
    adopt_escalation_plan_fallback,
    read_escalation_fallback,
)
from sase.agent.escalation_stage import stage_plan_handoff
from sase.axe.run_agent_exec import LoopState
from sase.axe.run_agent_exec_staged import StagedInlineContinuation
from sase.axe.run_agent_exec_staged_adopters import _adopt_pipe
from tests._axe_run_agent_exec_helpers import make_exec_ctx
from tests._escalation_helpers import write_stage_meta
from tests._plan_escalation_helpers import ESCALATE_DECISION, patch_plan_stage_core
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


def _escalated_pipe_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path, dict[str, Any]]:
    artifacts = tmp_path / "origin"
    artifacts.mkdir()
    write_stage_meta(artifacts)
    plan_file = tmp_path / "draft.md"
    plan_file.write_text(VALID_TALE, encoding="utf-8")
    patch_plan_stage_core(monkeypatch, decision=dict(ESCALATE_DECISION))
    decision = stage_plan_handoff(
        artifacts_dir=str(artifacts),
        trigger="tale_plan",
        draft_path=str(plan_file),
        tier="tale",
        bead_association={},
    )
    assert decision.record is not None
    record = dict(decision.record)
    record["staged_id"] = "stage-1"
    return artifacts, plan_file, record


def _adopt_pipe_continuation(
    tmp_path: Path, artifacts: Path
) -> StagedInlineContinuation:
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
    return StagedInlineContinuation(ctx=ctx, state=state)


def test_plan_pipe_falls_back_to_original_plan_on_launch_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sase_home = tmp_path / ".sase"
    redirect_sase_home(monkeypatch, sase_home)
    artifacts, _plan_file, record = _escalated_pipe_record(tmp_path, monkeypatch)
    captured: dict[str, Any] = {}

    def fake_plan_marker(plan_data, ctx, state, **kwargs):
        captured["plan_data"] = dict(plan_data)
        state.plan_gate_artifacts_dir = str(tmp_path / "gate")
        return "plan_outcome"

    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe.handle_staged_pipe_marker",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("provider gone")),
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_plan.handle_staged_plan_marker",
        fake_plan_marker,
    )
    monkeypatch.setattr(
        "sase.agent.escalation_adopt.fail_incident", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "sase.agent.escalation_adopt.incident_by_id",
        lambda _iid: {"incident_id": "inc-1", "state": "reserved"},
    )
    monkeypatch.setattr("sase.file_references.format_with_prettier", lambda raw: raw)
    continuation = _adopt_pipe_continuation(tmp_path, artifacts)
    staged_record = {
        "staged_id": "stage-1",
        "kind": "pipe",
        "payload": record["payload"],
    }
    outcome = _adopt_pipe(
        staged_record,
        {"name": "sess--code", "agent_session": "sess"},
        continuation,
        "reply",
    )
    plan_data = captured["plan_data"]
    assert Path(plan_data["plan_file"]).is_file()
    assert plan_data["escalation_unavailable"] == "escalation failed: provider gone"
    marker = read_escalation_fallback(str(artifacts), "stage-1")
    assert marker is not None
    assert marker["kind"] == "plan"
    assert marker["plan_file"] == plan_data["plan_file"]
    assert outcome.refs["escalation_fallback"] == "true"
    assert "successor_artifacts_dir" not in outcome.refs
    assert outcome.custodian == str(tmp_path / "gate")


def test_plan_fallback_replay_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sase_home = tmp_path / ".sase"
    redirect_sase_home(monkeypatch, sase_home)
    artifacts, _plan_file, record = _escalated_pipe_record(tmp_path, monkeypatch)
    calls: list[dict[str, Any]] = []

    def fake_plan_marker(plan_data, ctx, state, **kwargs):
        calls.append(dict(plan_data))
        state.plan_gate_artifacts_dir = str(tmp_path / "gate")
        return "plan_outcome"

    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe.handle_staged_pipe_marker",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("provider gone")),
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_plan.handle_staged_plan_marker",
        fake_plan_marker,
    )
    monkeypatch.setattr(
        "sase.agent.escalation_adopt.fail_incident", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "sase.agent.escalation_adopt.incident_by_id",
        lambda _iid: {"incident_id": "inc-1", "state": "reserved"},
    )
    monkeypatch.setattr("sase.file_references.format_with_prettier", lambda raw: raw)
    continuation = _adopt_pipe_continuation(tmp_path, artifacts)
    staged_record = {
        "staged_id": "stage-1",
        "kind": "pipe",
        "payload": record["payload"],
    }
    run_metadata = {"name": "sess--code", "agent_session": "sess"}
    first = _adopt_pipe(staged_record, run_metadata, continuation, "reply")
    second = _adopt_pipe(staged_record, run_metadata, continuation, "reply")
    assert len(calls) == 1
    assert second.refs["escalation_fallback"] == "true"
    assert second.custodian == first.custodian == str(tmp_path / "gate")


def test_plan_fallback_revalidates_changed_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sase_home = tmp_path / ".sase"
    redirect_sase_home(monkeypatch, sase_home)
    artifacts, plan_file, record = _escalated_pipe_record(tmp_path, monkeypatch)
    plan_file.write_text("not a plan at all\n", encoding="utf-8")
    continuation = _adopt_pipe_continuation(tmp_path, artifacts)
    from sase.agent.staged_handoff import StagedHandoffError

    with pytest.raises(StagedHandoffError, match="escalation failed"):
        adopt_escalation_plan_fallback(
            {"staged_id": "stage-1", "kind": "pipe", "payload": record["payload"]},
            continuation.ctx,
            continuation,
            "reply",
            reason="provider gone",
        )


def test_plan_draft_payload_requires_tier_and_path() -> None:
    assert (
        _plan_draft_from_escalation_payload(
            {"escalation": {"trigger": "tale_plan", "payload": {}}}
        )
        is None
    )
    assert (
        _plan_draft_from_escalation_payload(
            {
                "escalation": {
                    "trigger": "tale_plan",
                    "payload": {
                        "plan_draft": {"draft_path": "/tmp/d.md", "tier": "tale"}
                    },
                }
            }
        )
        is not None
    )
