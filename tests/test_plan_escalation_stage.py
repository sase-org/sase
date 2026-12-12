"""Stage-time plan escalation conversion, adoption fallback, and gate facts."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from sase.agent.escalation_adopt import (
    _plan_draft_from_escalation_payload,
    adopt_escalation_plan_fallback,
    read_escalation_fallback,
)
from sase.agent.escalation_prompt import build_escalation_successor_prompt
from sase.agent.escalation_stage import (
    ESCALATION_NAME_TOKEN,
    stage_plan_handoff,
)
from sase.agent.staged_handoff import STAGED_HANDOFF_FILENAME
from sase.axe.run_agent_exec import LoopState
from sase.axe.run_agent_exec_staged import StagedInlineContinuation
from sase.axe.run_agent_exec_staged_adopters import _adopt_pipe
from sase.main import plan_command_handler
from sase.plan_gate import _plan_action_data, build_plan_approval_gate_spec
from tests._axe_run_agent_exec_helpers import make_exec_ctx
from tests.conftest import redirect_sase_home
from tests.plan_command_handler_helpers import (
    VALID_EPIC,
    VALID_TALE,
    clear_bead_work_association_env,
    make_artifacts_dir,
)


@pytest.fixture(autouse=True)
def _clear_bead_work_association_env_fixture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_bead_work_association_env(monkeypatch)


def _write_meta(artifacts: Path, **fields: object) -> None:
    payload = {
        "name": "sess--code",
        "agent_session": "sess",
        **fields,
    }
    (artifacts / "agent_meta.json").write_text(json.dumps(payload), encoding="utf-8")


def _patch_core(
    monkeypatch: pytest.MonkeyPatch,
    *,
    decision: dict[str, object],
    reserved: dict[str, object] | None = None,
) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []

    class _Facts:
        policy = {
            "pipe_depth": 0,
            "incidents_used": 0,
            "ladder": [],
            "top_models": [],
        }
        model_facts: dict[str, object] = {}
        alias_candidates: dict[str, tuple[str, ...]] = {}

        def decision_request(self, trigger: str) -> dict[str, str]:
            return {"trigger": trigger}

    def fake_apply(
        event: dict[str, object], current: dict[str, object] | None = None
    ) -> dict[str, object]:
        events.append(dict(event))
        incident = dict(current or {})
        incident.update(dict(event))
        incident["state"] = {
            "reserve": "reserved",
            "fail_open": "fail_open",
            "forward": "forwarded",
            "resolve": "resolved",
            "fail": "failed",
            "launch": "launched",
        }.get(str(event.get("event")), "reserved")
        return {"incident": incident, "replayed": False}

    monkeypatch.setattr(
        "sase.agent._escalation_stage_plans.episode_key_for",
        lambda **kwargs: {
            "kind": "session_boundary",
            "session_id": kwargs["session_id"],
        },
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_plans.incident_for_episode", lambda _key: reserved
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_plans.session_incident_count", lambda _sid: 0
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_plans.apply_incident_event", fake_apply
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_plans.escalation_decision", lambda _req: decision
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_shared.capability_rank",
        lambda _req: {"rung": "@medium", "resolved_concrete": "claude/sonnet@high"},
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_shared.capability_rung_wire_schema_version",
        lambda: 1,
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_plans.gather_escalation_facts",
        lambda *_args, **_kwargs: _Facts(),
    )
    return events


_ESCALATE = {
    "verdict": "escalate",
    "from_rung": "@medium",
    "to_rung": "@large",
    "concrete": "claude/opus@xhigh",
    "provider_switched": False,
    "policy_digest": "v1",
}


def test_plan_successor_prompt_reviews_and_reproposes() -> None:
    prompt = build_escalation_successor_prompt(
        trigger="tale_plan",
        to_rung="@large",
        from_rung="@medium",
        plan={"draft_path": "/tmp/draft.md", "tier": "tale", "bead_association": {}},
    )
    assert "Take over the work" in prompt
    assert "sase plan propose" in prompt
    assert "review" in prompt.lower()
    assert "rewrite it freely" in prompt
    assert "no stale review or format stamp" in prompt
    assert "/tmp/draft.md" in prompt
    assert "sase questions" in prompt


def test_stage_plan_escalates_tale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(artifacts)
    events = _patch_core(monkeypatch, decision=dict(_ESCALATE))
    decision = stage_plan_handoff(
        artifacts_dir=str(artifacts),
        trigger="tale_plan",
        draft_path=str(tmp_path / "draft.md"),
        tier="tale",
        bead_association={"phase_bead": "sase-1x4.5"},
    )
    assert decision.record is not None
    assert decision.message is not None
    assert events[0]["event"] == "reserve"
    assert events[0]["trigger"] == "tale_plan"
    assert events[0]["staged_identity"] == decision.record["staged_id"]
    assert decision.record["kind"] == "pipe"
    assert decision.record["payload"]["name_token"] == ESCALATION_NAME_TOKEN
    assert decision.record["payload"]["reason"] == "tale plan floor escalation"
    escalation = decision.record["payload"]["escalation"]
    assert escalation["trigger"] == "tale_plan"
    assert escalation["to_rung"] == "@large"
    assert escalation["payload"]["plan_draft"]["draft_path"] == str(
        tmp_path / "draft.md"
    )
    assert escalation["payload"]["plan_draft"]["tier"] == "tale"
    assert escalation["payload"]["plan_draft"]["bead_association"] == {
        "phase_bead": "sase-1x4.5"
    }
    assert "@large" in decision.message
    assert "tale plan floor" in decision.message


def test_stage_plan_escalates_epic_with_own_trigger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(artifacts)
    events = _patch_core(monkeypatch, decision=dict(_ESCALATE))
    decision = stage_plan_handoff(
        artifacts_dir=str(artifacts),
        trigger="epic_plan",
        draft_path=str(tmp_path / "draft.md"),
        tier="epic",
        bead_association={},
    )
    assert decision.record is not None
    assert events[0]["trigger"] == "epic_plan"
    assert decision.record["payload"]["reason"] == "epic plan floor escalation"
    assert "epic plan floor" in (decision.message or "")


def test_stage_plan_fail_open_records_incident(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(artifacts)
    events = _patch_core(
        monkeypatch,
        decision={"verdict": "fail_open", "reason": "pipe chain is full"},
    )
    decision = stage_plan_handoff(
        artifacts_dir=str(artifacts),
        trigger="tale_plan",
        draft_path=str(tmp_path / "draft.md"),
        tier="tale",
    )
    assert decision.record is None
    assert events[0]["event"] == "fail_open"
    unavailable = decision.extras["escalation_unavailable"]
    assert unavailable == "escalation unavailable: pipe chain is full"
    assert decision.extras["asker_rank"]["rung"] == "@medium"


def test_epic_losing_the_reservation_race_is_not_relabelled_a_tale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.escalation_ledger import EpisodeAlreadyReserved

    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(artifacts)
    _patch_core(monkeypatch, decision=_ESCALATE)

    def lose_the_race(_event: object, **_kwargs: object) -> None:
        raise EpisodeAlreadyReserved({"incident_id": "other", "state": "launched"})

    monkeypatch.setattr(
        "sase.agent._escalation_stage_plans.apply_incident_event", lose_the_race
    )

    decision = stage_plan_handoff(
        artifacts_dir=str(artifacts),
        trigger="epic_plan",
        draft_path=str(tmp_path / "draft.md"),
        tier="epic",
    )

    assert decision.record is None
    assert decision.extras["asker_rank"]["trigger"] == "epic_plan"
    assert decision.extras["asker_rank"]["policy_digest"] == "v1"


def test_stage_plan_proceed_carries_asker_rank(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(artifacts)
    _patch_core(
        monkeypatch,
        decision={"verdict": "proceed", "policy_digest": "applied-plan-digest"},
    )
    decision = stage_plan_handoff(
        artifacts_dir=str(artifacts),
        trigger="tale_plan",
        draft_path=str(tmp_path / "draft.md"),
        tier="tale",
    )
    assert decision.record is None
    assert decision.extras["asker_rank"]["rung"] == "@medium"


def test_plan_reserved_replay_keeps_pipe_depth_and_policy_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(artifacts)
    asker_rank = {
        "trigger": "tale_plan",
        "budget_used": 1,
        "pipe_depth": 2,
        "policy_digest": "original-plan-digest",
    }
    reserved = {
        "incident_id": "inc-plan",
        "state": "reserved",
        "staged_identity": "stage-plan",
        "trigger": "tale_plan",
        "from_rung": "@medium",
        "to_rung": "@large",
        "concrete": "claude/opus@xhigh",
        "predecessor": "sess--code",
        "payload": {
            "plan_draft": {
                "draft_path": "/tmp/original-plan.md",
                "tier": "tale",
                "bead_association": {},
            },
            "pipe_depth": 2,
            "asker_rank": asker_rank,
        },
    }
    _patch_core(
        monkeypatch,
        decision={"verdict": "fail_open", "reason": "budget spent"},
        reserved=reserved,
    )

    result = stage_plan_handoff(
        artifacts_dir=str(artifacts),
        trigger="tale_plan",
        draft_path="/tmp/new-plan.md",
        tier="tale",
    )

    assert result.record is not None
    assert result.record["payload"]["pipe_depth"] == 2
    assert result.record["staged_id"] == "stage-plan"
    assert result.record["payload"]["escalation"]["payload"]["asker_rank"] == asker_rank


def test_plan_reserved_replay_at_floor_uses_human_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(artifacts)
    reserved = {
        "incident_id": "inc-plan",
        "state": "reserved",
        "staged_identity": "stage-plan",
        "trigger": "tale_plan",
        "to_rung": "@large",
        "concrete": "claude/opus@xhigh",
        "payload": {
            "plan_draft": {
                "draft_path": "/tmp/original-plan.md",
                "tier": "tale",
                "bead_association": {},
            }
        },
    }
    _patch_core(monkeypatch, decision={"verdict": "proceed"}, reserved=reserved)

    result = stage_plan_handoff(
        artifacts_dir=str(artifacts),
        trigger="tale_plan",
        draft_path="/tmp/new-plan.md",
        tier="tale",
    )

    assert result.record is None
    assert result.forward_incident_id == "inc-plan"
    assert "escalation_unavailable" not in result.extras


def test_lineage_bearing_plan_forwards_with_category(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(
        artifacts,
        escalation_lineage={
            "incident_id": "inc-1",
            "trigger": "tale_plan",
            "from_rung": "@medium",
            "to_rung": "@large",
            "predecessor": "sess--code",
        },
    )
    _patch_core(monkeypatch, decision={"verdict": "proceed"})
    events: list[dict[str, object]] = []
    monkeypatch.setattr(
        "sase.agent._escalation_stage_lifecycle.incident_by_id",
        lambda _iid: {"incident_id": "inc-1", "state": "launched"},
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_lifecycle.apply_incident_event",
        lambda event, current=None: (
            events.append(dict(event)) or {"incident": {"state": "forwarded"}}
        ),
    )
    decision = stage_plan_handoff(
        artifacts_dir=str(artifacts),
        trigger="tale_plan",
        draft_path=str(tmp_path / "draft.md"),
        tier="tale",
        forward_category="authority",
    )
    assert decision.record is None
    assert decision.extras["forward_category"] == "authority"
    assert decision.forward_incident_id == "inc-1"
    assert events == []
    from sase.agent.escalation_stage import forward_escalation_incident

    forward_escalation_incident("inc-1", category=decision.forward_category)
    assert events[0]["event"] == "forward"
    assert events[0]["category"] == "authority"


def test_reserved_plan_pipe_is_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _write_meta(artifacts)
    reserved = {
        "incident_id": "inc-1",
        "state": "reserved",
        "staged_identity": "stage-9",
        "trigger": "tale_plan",
        "from_rung": "@medium",
        "to_rung": "@large",
        "concrete": "claude/opus@xhigh",
        "provider_switched": False,
        "predecessor": "sess--code",
        "payload": {
            "plan_draft": {
                "draft_path": str(tmp_path / "draft.md"),
                "tier": "tale",
                "bead_association": {},
            }
        },
    }
    events = _patch_core(monkeypatch, decision=dict(_ESCALATE), reserved=reserved)
    decision = stage_plan_handoff(
        artifacts_dir=str(artifacts),
        trigger="tale_plan",
        draft_path=str(tmp_path / "draft.md"),
        tier="tale",
    )
    assert decision.record is not None
    assert decision.record["staged_id"] == "stage-9"
    assert events == []


def _prepare_propose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str
) -> tuple[Path, Path, Path]:
    sase_home = tmp_path / ".sase"
    redirect_sase_home(monkeypatch, sase_home)
    artifacts_dir = make_artifacts_dir(sase_home)
    _write_meta(artifacts_dir)
    plan_file = tmp_path / "plan.md"
    plan_file.write_text(content, encoding="utf-8")
    monkeypatch.setenv("SASE_AGENT", "agent-x")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts_dir))
    return artifacts_dir, plan_file, sase_home


def test_below_floor_tale_converts_before_archive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    artifacts_dir, plan_file, sase_home = _prepare_propose(
        tmp_path, monkeypatch, VALID_TALE
    )
    _patch_core(monkeypatch, decision=dict(_ESCALATE))
    with (
        patch(
            "sase.file_references.format_with_prettier",
            side_effect=lambda raw: raw,
        ),
        pytest.raises(SystemExit) as staged_exit,
    ):
        plan_command_handler.handle_plan_propose_command(str(plan_file))

    assert staged_exit.value.code == 0
    record = json.loads(
        (artifacts_dir / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "pipe"
    assert record["payload"]["name_token"] == ESCALATION_NAME_TOKEN
    assert record["payload"]["escalation"]["trigger"] == "tale_plan"
    assert "sase plan propose" in record["payload"]["prompt"]
    # The draft is carried, never archived: the scratch file is untouched.
    assert plan_file.read_text(encoding="utf-8") == VALID_TALE
    assert list((sase_home / "plans").rglob("*.md")) == []
    output = capsys.readouterr().out
    assert "Staged escalation to @large (below tale plan floor)" in output
    assert output.rstrip().endswith("Finish with /sase_final.")


def test_below_floor_epic_converts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts_dir, plan_file, _sase_home = _prepare_propose(
        tmp_path, monkeypatch, VALID_EPIC
    )
    _patch_core(monkeypatch, decision=dict(_ESCALATE))
    with (
        patch(
            "sase.file_references.format_with_prettier",
            side_effect=lambda raw: raw,
        ),
        pytest.raises(SystemExit) as staged_exit,
    ):
        plan_command_handler.handle_plan_propose_command(str(plan_file))

    assert staged_exit.value.code == 0
    record = json.loads(
        (artifacts_dir / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "pipe"
    assert record["payload"]["escalation"]["trigger"] == "epic_plan"


def test_at_floor_stages_plan_with_asker_rank(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts_dir, plan_file, sase_home = _prepare_propose(
        tmp_path, monkeypatch, VALID_TALE
    )
    _patch_core(
        monkeypatch,
        decision={"verdict": "proceed", "policy_digest": "applied-plan-digest"},
    )
    with (
        patch(
            "sase.file_references.format_with_prettier",
            side_effect=lambda raw: raw,
        ),
        pytest.raises(SystemExit) as staged_exit,
    ):
        plan_command_handler.handle_plan_propose_command(str(plan_file))

    assert staged_exit.value.code == 0
    record = json.loads(
        (artifacts_dir / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "plan"
    assert record["payload"]["asker_rank"]["rung"] == "@medium"
    assert record["payload"]["asker_rank"]["trigger"] == "tale_plan"
    assert record["payload"]["asker_rank"]["policy_digest"] == "applied-plan-digest"
    assert Path(record["payload"]["plan_file"]).is_file()
    assert not plan_file.exists()


def test_auto_below_floor_converts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts_dir, plan_file, _sase_home = _prepare_propose(
        tmp_path, monkeypatch, VALID_TALE
    )
    _write_meta(artifacts_dir, approve=True)
    _patch_core(monkeypatch, decision=dict(_ESCALATE))
    with (
        patch(
            "sase.file_references.format_with_prettier",
            side_effect=lambda raw: raw,
        ),
        pytest.raises(SystemExit) as staged_exit,
    ):
        plan_command_handler.handle_plan_propose_command(str(plan_file))

    assert staged_exit.value.code == 0
    record = json.loads(
        (artifacts_dir / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "pipe"


def test_auto_at_floor_stages_plan_as_today(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    artifacts_dir, plan_file, _sase_home = _prepare_propose(
        tmp_path, monkeypatch, VALID_TALE
    )
    _write_meta(artifacts_dir, approve=True)
    _patch_core(monkeypatch, decision={"verdict": "proceed"})
    with (
        patch(
            "sase.file_references.format_with_prettier",
            side_effect=lambda raw: raw,
        ),
        pytest.raises(SystemExit) as staged_exit,
    ):
        plan_command_handler.handle_plan_propose_command(str(plan_file))

    assert staged_exit.value.code == 0
    record = json.loads(
        (artifacts_dir / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "plan"
    output = capsys.readouterr().out
    assert "Staged plan proposal" in output


def test_lineage_plan_forwards_after_handoff_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts_dir, plan_file, _sase_home = _prepare_propose(
        tmp_path, monkeypatch, VALID_TALE
    )
    _write_meta(
        artifacts_dir,
        escalation_lineage={
            "incident_id": "inc-plan-forward",
            "trigger": "question",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "predecessor": "sess--code",
        },
    )
    _patch_core(
        monkeypatch,
        decision={"verdict": "proceed", "policy_digest": "forward-plan-digest"},
    )
    order: list[str] = []
    monkeypatch.setattr(
        "sase.agent.staged_handoff.write_staged_handoff",
        lambda *_args, **_kwargs: order.append("write"),
    )
    monkeypatch.setattr(
        "sase.agent.escalation_stage.forward_escalation_incident",
        lambda *_args, **_kwargs: order.append("forward"),
    )

    with (
        patch("sase.file_references.format_with_prettier", side_effect=lambda raw: raw),
        pytest.raises(SystemExit) as staged_exit,
    ):
        plan_command_handler.handle_plan_propose_command(str(plan_file))

    assert staged_exit.value.code == 0
    assert order == ["write", "forward"]


def test_auto_approved_lineage_plan_is_not_forwarded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts_dir, plan_file, _sase_home = _prepare_propose(
        tmp_path, monkeypatch, VALID_TALE
    )
    _write_meta(
        artifacts_dir,
        approve=True,
        escalation_lineage={
            "incident_id": "inc-plan-auto",
            "trigger": "question",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "predecessor": "sess--code",
        },
    )
    _patch_core(monkeypatch, decision={"verdict": "proceed"})
    forwarded: list[str] = []
    monkeypatch.setattr(
        "sase.agent.escalation_stage.forward_escalation_incident",
        lambda incident_id, **_kwargs: forwarded.append(incident_id),
    )

    with (
        patch("sase.file_references.format_with_prettier", side_effect=lambda raw: raw),
        pytest.raises(SystemExit) as staged_exit,
    ):
        plan_command_handler.handle_plan_propose_command(str(plan_file))

    assert staged_exit.value.code == 0
    assert forwarded == []


def test_failed_plan_handoff_write_does_not_forward(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.staged_handoff import StagedHandoffError

    artifacts_dir, plan_file, _sase_home = _prepare_propose(
        tmp_path, monkeypatch, VALID_TALE
    )
    _write_meta(
        artifacts_dir,
        escalation_lineage={
            "incident_id": "inc-plan-failed-write",
            "trigger": "question",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "predecessor": "sess--code",
        },
    )
    _patch_core(monkeypatch, decision={"verdict": "proceed"})
    monkeypatch.setattr(
        "sase.agent.staged_handoff.write_staged_handoff",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            StagedHandoffError("stage write failed")
        ),
    )
    forwarded: list[str] = []
    monkeypatch.setattr(
        "sase.agent.escalation_stage.forward_escalation_incident",
        lambda incident_id, **_kwargs: forwarded.append(incident_id),
    )

    with (
        patch("sase.file_references.format_with_prettier", side_effect=lambda raw: raw),
        pytest.raises(SystemExit) as staged_exit,
    ):
        plan_command_handler.handle_plan_propose_command(str(plan_file))

    assert staged_exit.value.code == 1
    assert forwarded == []


def test_fail_open_stages_plan_with_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts_dir, plan_file, _sase_home = _prepare_propose(
        tmp_path, monkeypatch, VALID_TALE
    )
    _patch_core(
        monkeypatch,
        decision={
            "verdict": "fail_open",
            "reason": "no candidate",
            "policy_digest": "fail-open-plan-digest",
        },
    )
    with (
        patch(
            "sase.file_references.format_with_prettier",
            side_effect=lambda raw: raw,
        ),
        pytest.raises(SystemExit) as staged_exit,
    ):
        plan_command_handler.handle_plan_propose_command(str(plan_file))

    assert staged_exit.value.code == 0
    record = json.loads(
        (artifacts_dir / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "plan"
    assert (
        record["payload"]["escalation_unavailable"]
        == "escalation unavailable: no candidate"
    )
    assert record["payload"]["asker_rank"]["policy_digest"] == "fail-open-plan-digest"


def _escalated_pipe_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path, dict[str, Any]]:
    artifacts = tmp_path / "origin"
    artifacts.mkdir()
    _write_meta(artifacts)
    plan_file = tmp_path / "draft.md"
    plan_file.write_text(VALID_TALE, encoding="utf-8")
    _patch_core(monkeypatch, decision=dict(_ESCALATE))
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


def test_plan_action_data_records_asker_rank() -> None:
    action_data = _plan_action_data(
        original_plan_file="/tmp/plan.md",
        session_id="s1",
        agent_name="agent",
        agent_model=None,
        agent_llm_provider=None,
        agent_runtime=None,
        agent_vcs_tag=None,
        asker_rank={
            "rung": "@medium",
            "resolved_concrete": "c",
            "requested_alias": "@medium",
            "alias_trail": [],
            "policy_digest": "v1",
            "pinned_exempt": False,
        },
        escalation_unavailable="escalation unavailable: no candidate",
        forward_category="secret",
    )
    assert action_data["asker_rung"] == "@medium"
    assert action_data["asker_policy_digest"] == "v1"
    assert json.loads(action_data["asker_rank"])["rung"] == "@medium"
    assert (
        action_data["escalation_unavailable"] == "escalation unavailable: no candidate"
    )
    assert action_data["forward_category"] == "secret"


def test_plan_gate_spec_carries_asker_rank(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan_file = tmp_path / "plan.md"
    plan_file.write_text(VALID_TALE, encoding="utf-8")
    spec = build_plan_approval_gate_spec(
        plan_file,
        "s1",
        asker_rank={"rung": "@xlarge", "policy_digest": "v9"},
    )
    action_data = spec["presentation"]["action_data"]
    assert action_data["asker_rung"] == "@xlarge"
    assert action_data["asker_policy_digest"] == "v9"


def test_plan_adoption_threads_asker_fields_to_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.axe.run_agent_exec_plan import handle_staged_plan_marker

    sase_home = tmp_path / ".sase"
    redirect_sase_home(monkeypatch, sase_home)
    ctx_seed = make_exec_ctx(tmp_path, is_home_mode=False)
    artifacts = Path(ctx_seed.artifacts_dir)
    _write_meta(artifacts)
    plan_file = tmp_path / "plan.md"
    plan_file.write_text(VALID_TALE, encoding="utf-8")
    captured: dict[str, Any] = {}

    def fake_create(
        plan_file_arg: str,
        *,
        session_id: str,
        ctx: Any,
        state: Any,
        agent_runtime: Any,
        approval_context: Any = None,
        asker_rank: Any = None,
        escalation_unavailable: Any = None,
        forward_category: Any = None,
        allow_auto: bool = True,
    ) -> Any:
        captured.update(
            {
                "allow_auto": allow_auto,
                "asker_rank": asker_rank,
                "escalation_unavailable": escalation_unavailable,
                "forward_category": forward_category,
            }
        )
        creation = MagicMock()
        creation.should_handoff = True
        creation.record = MagicMock(
            artifacts_dir=str(artifacts / "gate"),
            gate_id="gate-1",
            member_agent_name="member",
            kind="plan",
        )
        creation.gate = MagicMock(notification_id=None)
        return creation

    monkeypatch.setattr("sase.plan_gate_turn.create_plan_gate_turn", fake_create)
    monkeypatch.setattr(
        "sase.history.chat.save_chat_history", lambda **_kwargs: str(artifacts / "c.md")
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_gate.handle_gate_marker",
        lambda *_args, **_kwargs: "gate_outcome",
    )
    ctx = replace(
        ctx_seed,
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
        question_base_prompt="p",
        question_base_authored_request="p",
        authored_local_request="p",
        initial_authored_local_request="p",
    )
    handle_staged_plan_marker(
        {
            "plan_file": str(plan_file),
            "asker_rank": {"rung": "@medium", "policy_digest": "v1"},
            "escalation_unavailable": "escalation failed: provider gone",
            "forward_category": "secret",
        },
        ctx,
        state,
        planner_response="reply",
        staged_id="stage-1",
    )
    assert captured["asker_rank"] == {"rung": "@medium", "policy_digest": "v1"}
    assert captured["escalation_unavailable"] == "escalation failed: provider gone"
    assert captured["forward_category"] == "secret"
    # A live adoption still honours the creator's own autonomy record.
    assert captured["allow_auto"] is True


def test_plan_chain_esc_suffix_is_canonical() -> None:
    from sase.plan_chain import (
        PLAN_CHAIN_ESCALATION_SUFFIX,
        canonical_plan_chain_suffix,
    )

    assert PLAN_CHAIN_ESCALATION_SUFFIX == "--esc"
    assert canonical_plan_chain_suffix("--esc") == "--esc"
