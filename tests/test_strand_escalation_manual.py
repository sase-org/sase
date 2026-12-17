"""Manual stranded-resolve Escalate planner."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from sase.agent.escalation_facts import EscalationFacts
from sase.agent.strand_escalation_launch import already_escalated_reason
from sase.agent.strand_escalation_manual import (
    ALREADY_HAS_INCIDENT_REASON,
    AT_OR_ABOVE_FLOOR_REASON,
    ManualStrandEscalateDisabled,
    NO_FLOOR_TARGET_REASON,
    NO_LAST_TURN_REASON,
    execute_manual_strand_escalation,
    plan_manual_strand_escalation,
)
from sase.config.escalation import EscalationConfig, EscalationFloorsConfig
from sase.core.stranded_work_facade import StrandedWorkVerdict


def _verdict(**kwargs: object) -> StrandedWorkVerdict:
    values: dict[str, object] = {
        "bead_id": "sase-demo.1",
        "kind": "phase",
        "state": "stranded",
        "reason": "failed",
        "last_turn": "sase-demo.1--3",
        "last_turn_artifact_dir": "/tmp/last-turn",
        "since": 1_800_000_000.0,
    }
    values.update(kwargs)
    return StrandedWorkVerdict(**values)  # type: ignore[arg-type]


def _facts() -> EscalationFacts:
    return EscalationFacts(
        model_facts={
            "alias": "@medium",
            "alias_trail": [],
            "provider": "claude",
            "model": "sonnet",
            "effort": "xhigh",
            "lineage_to_rung": None,
        },
        alias_candidates={"@xlarge": ("claude/opus@xhigh",)},
        policy={
            "floors": {"strand": "@xlarge"},
            "ladder": ["@xsmall", "@small", "@medium", "@large", "@xlarge"],
            "top_models": [],
            "pinned": True,
            "respect_pinned_models": True,
        },
    )


def _patch_plan(
    monkeypatch: pytest.MonkeyPatch,
    *,
    lineage: object | None = None,
    existing: dict[str, object] | None = None,
    rank: dict[str, object] | None = None,
    decision: dict[str, object] | None = None,
    floor: str | None = "@xlarge",
) -> list[dict[str, object]]:
    captured: list[dict[str, object]] = []
    monkeypatch.setattr(
        "sase.agent.strand_escalation_manual.get_escalation_config",
        lambda: EscalationConfig(floors=EscalationFloorsConfig(strand=floor)),
    )
    monkeypatch.setattr(
        "sase.agent.strand_escalation_manual.read_escalation_lineage",
        lambda _path: lineage,
    )
    monkeypatch.setattr(
        "sase.agent.strand_escalation_manual.episode_key_for",
        lambda **kwargs: {"kind": "strand", **kwargs},
    )
    monkeypatch.setattr(
        "sase.agent.strand_escalation_manual.incident_for_episode",
        lambda _key: existing,
    )
    monkeypatch.setattr(
        "sase.agent.strand_escalation_manual.gather_escalation_facts",
        lambda _path: _facts(),
    )
    monkeypatch.setattr(
        "sase.agent.strand_escalation_manual.capability_rung_wire_schema_version",
        lambda: 1,
    )
    monkeypatch.setattr(
        "sase.agent.strand_escalation_manual.capability_rank",
        lambda request: captured.append(dict(request)) or (rank or {"rung": "@medium"}),
    )
    monkeypatch.setattr(
        "sase.agent.strand_escalation_manual.escalation_decision",
        lambda request: (
            captured.append(dict(request))
            or (
                decision
                or {
                    "verdict": "escalate",
                    "from_rung": "@medium",
                    "to_rung": "@xlarge",
                    "concrete": "claude/opus@xhigh",
                }
            )
        ),
    )
    return captured


def test_already_escalated_lineage_disables_and_notes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_plan(
        monkeypatch,
        lineage=SimpleNamespace(trigger="strand", to_rung="@xlarge"),
    )
    plan = plan_manual_strand_escalation("demo", _verdict())
    assert plan.disabled_reason == already_escalated_reason("@xlarge")
    assert plan.already_escalated_rung == "@xlarge"


def test_existing_episode_incident_disables(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_plan(
        monkeypatch,
        existing={"incident_id": "inc-1", "to_rung": "@xlarge"},
    )
    plan = plan_manual_strand_escalation("demo", _verdict())
    assert plan.disabled_reason == already_escalated_reason("@xlarge")
    assert plan.already_escalated_rung == "@xlarge"


def test_existing_incident_without_rung_uses_generic_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_plan(monkeypatch, existing={"incident_id": "inc-1"})
    plan = plan_manual_strand_escalation("demo", _verdict())
    assert plan.disabled_reason == ALREADY_HAS_INCIDENT_REASON


def test_at_or_above_floor_disables(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_plan(monkeypatch, rank={"rung": "@xlarge"})
    plan = plan_manual_strand_escalation("demo", _verdict())
    assert plan.disabled_reason == AT_OR_ABOVE_FLOOR_REASON


def test_no_floor_target_disables(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_plan(
        monkeypatch,
        decision={"verdict": "fail_open", "reason": "no candidate"},
    )
    plan = plan_manual_strand_escalation("demo", _verdict())
    assert plan.disabled_reason == NO_FLOOR_TARGET_REASON


def test_missing_last_turn_disables(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_plan(monkeypatch)
    plan = plan_manual_strand_escalation(
        "demo",
        _verdict(last_turn=None, last_turn_artifact_dir=None),
    )
    assert plan.disabled_reason == NO_LAST_TURN_REASON


def test_coder_below_floor_manual_escalate_not_at_or_above_floor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_plan(monkeypatch)
    plan = plan_manual_strand_escalation(
        "demo",
        _verdict(
            reason="kept",
            last_turn="sase-demo.1--code",
            last_turn_artifact_dir="/tmp/coder",
        ),
    )
    assert plan.disabled_reason != AT_OR_ABOVE_FLOOR_REASON
    assert plan.disabled_reason is None


def test_backlog_failed_cause_is_eligible(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = _patch_plan(monkeypatch)
    plan = plan_manual_strand_escalation("demo", _verdict(reason="failed"))
    assert plan.disabled_reason is None
    assert plan.decision is not None
    assert plan.decision["concrete"] == "claude/opus@xhigh"
    assert any(item.get("trigger") == "strand" for item in captured)
    assert captured[-1]["policy"]["pinned"] is False


def test_execute_reserves_then_launches(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_plan(monkeypatch)
    reserved: list[object] = []
    launched: list[object] = []
    monkeypatch.setattr(
        "sase.agent.strand_escalation_manual.reserve_strand_escalation_incident",
        lambda *args, **kwargs: (
            reserved.append((args, kwargs))
            or {"incident_id": "inc-9", "staged_identity": "strand:inc-9"}
        ),
    )
    monkeypatch.setattr(
        "sase.agent.strand_escalation_manual.submit_reserved_strand_escalation",
        lambda incident: launched.append(incident) or SimpleNamespace(proc_id="p"),
    )
    proc = execute_manual_strand_escalation(
        "demo", _verdict(owner="stranded-session", session="session-root")
    )
    assert proc.proc_id == "p"
    assert reserved
    assert launched[0]["incident_id"] == "inc-9"
    assert reserved[0][1]["stranded_assignee"] == "stranded-session"
    assert reserved[0][1]["session"] == "session-root"


def test_execute_raises_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_plan(monkeypatch, rank={"rung": "@xlarge"})
    with pytest.raises(ManualStrandEscalateDisabled, match=AT_OR_ABOVE_FLOOR_REASON):
        execute_manual_strand_escalation("demo", _verdict())


def test_manual_submission_failure_marks_reserved_incident_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_plan(monkeypatch)
    failed: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "sase.agent.strand_escalation_manual.reserve_strand_escalation_incident",
        lambda *_args, **_kwargs: {
            "incident_id": "inc-manual",
            "staged_identity": "strand:inc-manual",
        },
    )
    monkeypatch.setattr(
        "sase.agent.strand_escalation_manual.submit_reserved_strand_escalation",
        lambda _incident: (_ for _ in ()).throw(RuntimeError("lease unavailable")),
    )
    monkeypatch.setattr(
        "sase.agent.strand_escalation_manual.fail_incident",
        lambda incident_id, reason: failed.append((incident_id, reason)),
    )

    with pytest.raises(RuntimeError, match="lease unavailable"):
        execute_manual_strand_escalation("demo", _verdict())

    assert failed == [("inc-manual", "launch submission failed: lease unavailable")]


def test_manual_reservation_race_reports_existing_episode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.agent.escalation_ledger import EpisodeAlreadyReserved

    _patch_plan(monkeypatch)
    monkeypatch.setattr(
        "sase.agent.strand_escalation_manual.reserve_strand_escalation_incident",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            EpisodeAlreadyReserved(
                {"incident_id": "inc-existing", "to_rung": "@xlarge"}
            )
        ),
    )

    with pytest.raises(
        ManualStrandEscalateDisabled, match="already escalated to @xlarge"
    ):
        execute_manual_strand_escalation("demo", _verdict())
