"""Stage-time plan escalation decisions, reserved replay, and lineage forwarding."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.agent.escalation_prompt import build_escalation_successor_prompt
from sase.agent.escalation_stage import (
    ESCALATION_NAME_TOKEN,
    stage_plan_handoff,
)
from tests._escalation_helpers import write_stage_meta
from tests._plan_escalation_helpers import ESCALATE_DECISION, patch_plan_stage_core
from tests.plan_command_handler_helpers import clear_bead_work_association_env


@pytest.fixture(autouse=True)
def _clear_bead_work_association_env_fixture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_bead_work_association_env(monkeypatch)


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
    write_stage_meta(artifacts)
    events = patch_plan_stage_core(monkeypatch, decision=dict(ESCALATE_DECISION))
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
    write_stage_meta(artifacts)
    events = patch_plan_stage_core(monkeypatch, decision=dict(ESCALATE_DECISION))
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
    write_stage_meta(artifacts)
    events = patch_plan_stage_core(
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
    write_stage_meta(artifacts)
    patch_plan_stage_core(monkeypatch, decision=ESCALATE_DECISION)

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
    write_stage_meta(artifacts)
    patch_plan_stage_core(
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
    write_stage_meta(artifacts)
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
    patch_plan_stage_core(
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
    write_stage_meta(artifacts)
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
    patch_plan_stage_core(
        monkeypatch, decision={"verdict": "proceed"}, reserved=reserved
    )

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
    write_stage_meta(
        artifacts,
        escalation_lineage={
            "incident_id": "inc-1",
            "trigger": "tale_plan",
            "from_rung": "@medium",
            "to_rung": "@large",
            "predecessor": "sess--code",
        },
    )
    patch_plan_stage_core(monkeypatch, decision={"verdict": "proceed"})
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
    write_stage_meta(artifacts)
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
    events = patch_plan_stage_core(
        monkeypatch, decision=dict(ESCALATE_DECISION), reserved=reserved
    )
    decision = stage_plan_handoff(
        artifacts_dir=str(artifacts),
        trigger="tale_plan",
        draft_path=str(tmp_path / "draft.md"),
        tier="tale",
    )
    assert decision.record is not None
    assert decision.record["staged_id"] == "stage-9"
    assert events == []


def test_plan_chain_esc_suffix_is_canonical() -> None:
    from sase.plan_chain import (
        PLAN_CHAIN_ESCALATION_SUFFIX,
        canonical_plan_chain_suffix,
    )

    assert PLAN_CHAIN_ESCALATION_SUFFIX == "--esc"
    assert canonical_plan_chain_suffix("--esc") == "--esc"
