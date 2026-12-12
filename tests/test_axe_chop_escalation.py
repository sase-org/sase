"""Escalation chop reconciliation and bounded strand policy tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import sase.scripts.sase_chop_escalation_chop as job
from sase.agent.escalation_facts import EscalationFacts
from sase.agent.escalation_publish import PublishedBoundary
from sase.agent.escalation_strand_facts import strand_eligibility
from sase.config.escalation import EscalationConfig
from sase.core.stranded_work_facade import StrandedWorkVerdict


@pytest.mark.parametrize(
    ("outcome", "expected_state", "note"),
    [
        ("failed", "failed", "escalation failed: failed"),
        ("lost", "failed", "escalation failed: lost"),
        ("stopped", "cancelled", "escalation stopped"),
    ],
)
def test_reconcile_terminal_successor_publishes_boundary(
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
    expected_state: str,
    note: str,
) -> None:
    incident = {
        "incident_id": "inc-123",
        "trigger": "question",
        "state": "launched",
        "successor": "answerer",
        "updated_at": "2026-01-01T00:00:00+00:00",
        "payload": {"questions_json": [{"question": "May I proceed?"}]},
    }
    captured: list[dict[str, object]] = []
    transitions: list[tuple[str, str]] = []
    monkeypatch.setattr(
        job,
        "find_named_agent",
        lambda *_args, **_kwargs: SimpleNamespace(
            is_done=True,
            outcome=outcome,
            name="answerer",
            artifacts_dir="/tmp/answerer",
        ),
    )
    monkeypatch.setattr(
        job,
        "fail_incident",
        lambda incident_id, reason: (
            transitions.append((incident_id, reason))
            or {"incident": {**incident, "state": "failed", "reason": reason}}
        ),
    )
    monkeypatch.setattr(
        job,
        "cancel_incident",
        lambda incident_id, reason: (
            transitions.append((incident_id, reason))
            or {"incident": {**incident, "state": "cancelled", "reason": reason}}
        ),
    )

    def fake_publish(published_incident, *, headline, now):
        captured.append(
            {
                "incident": published_incident,
                "headline": headline,
                "now": now,
            }
        )
        return PublishedBoundary(kind="question", gate_id="gate-1")

    monkeypatch.setattr(
        "sase.agent.escalation_publish.publish_withheld_boundary",
        fake_publish,
    )

    counts = job._Counts()
    job._reconcile_one(incident, now=1_800_000_000.0, counts=counts)

    assert transitions == [("inc-123", outcome)]
    assert expected_state == ("cancelled" if outcome == "stopped" else "failed")
    assert counts.cancelled == (1 if outcome == "stopped" else 0)
    assert counts.failed == (0 if outcome == "stopped" else 1)
    assert len(captured) == 1
    assert captured[0]["headline"] == note
    assert captured[0]["incident"]["incident_id"] == "inc-123"


def test_reconcile_missing_successor_waits_for_settlement_grace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = {
        "incident_id": "inc-missing",
        "trigger": "question",
        "state": "launched",
        "successor": "missing-agent",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    failed: list[tuple[str, str]] = []
    monkeypatch.setattr(job, "find_named_agent", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        job,
        "fail_incident",
        lambda incident_id, reason: failed.append((incident_id, reason)),
    )

    counts = job._Counts()
    job._reconcile_one(incident, now=1_800_000_000.0, counts=counts)

    assert failed == [("inc-missing", "successor disappeared")]


def test_restranded_strand_successor_forwards_instead_of_escalating_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = {"incident_id": "inc-strand", "state": "launched", "to_rung": "@xlarge"}
    captured: list[dict[str, object]] = []
    monkeypatch.setattr(
        "sase.agent.escalation_lineage.read_escalation_lineage",
        lambda _path: SimpleNamespace(incident_id="inc-strand", trigger="strand"),
    )
    monkeypatch.setattr(job, "incident_by_id", lambda _incident_id: incident)
    monkeypatch.setattr(
        job,
        "apply_incident_event",
        lambda event, **_kwargs: captured.append(dict(event)),
    )

    counts = job._Counts()
    forwarded = job._forward_restranded(
        StrandedWorkVerdict(
            bead_id="sase-1x4.6",
            kind="phase",
            state="stranded",
            reason="kept",
            last_turn_artifact_dir="/tmp/escalated-agent",
        ),
        counts=counts,
    )

    assert forwarded
    assert counts.forwarded == 1
    assert captured[0]["event"] == "forward"
    assert captured[0]["category"] == "stranded"
    assert captured[0]["reason"] == "already escalated to @xlarge"


def test_strand_eligibility_request_uses_core_policy_wire(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.agent import escalation_strand_facts as facts_module

    (tmp_path / "agent_meta.json").write_text("{}\n", encoding="utf-8")
    facts = EscalationFacts(
        model_facts={
            "alias": "@medium",
            "alias_trail": [],
            "provider": "claude",
            "model": "sonnet",
            "effort": "xhigh",
            "lineage_to_rung": None,
        },
        alias_candidates={"@xlarge": ("claude/opus@xhigh",)},
        policy={"pinned": False},
    )
    monkeypatch.setattr(facts_module, "gather_escalation_facts", lambda _path: facts)
    monkeypatch.setattr(facts_module, "get_escalation_config", EscalationConfig)
    monkeypatch.setattr(facts_module, "is_process_alive", lambda *_args: False)
    monkeypatch.setattr(facts_module, "has_pending_staged_handoff", lambda _path: False)
    captured: list[dict[str, object]] = []
    monkeypatch.setattr(
        facts_module,
        "strand_escalation_eligible",
        lambda request: captured.append(dict(request)) or {"eligible": False},
    )
    verdict = StrandedWorkVerdict(
        bead_id="sase-1x4.6",
        kind="phase",
        state="stranded",
        reason="kept",
        last_turn="agent-a",
        last_turn_artifact_dir=str(tmp_path),
        since=1_700_000_000.0,
    )

    result, returned_facts = strand_eligibility(
        "sase",
        verdict,
        now=1_800_000_000.0,
        rollout_cutoff=1_600_000_000.0,
        ledger={"incidents": []},
    )

    assert result == {"eligible": False}
    assert returned_facts is facts
    request = captured[0]
    assert set(request) == {
        "schema_version",
        "verdict",
        "last_turn_facts",
        "policy",
        "ledger",
        "now",
        "project",
        "alias_candidates",
    }
    assert request["policy"] == {
        "floors": {"strand": "@xlarge"},
        "ladder": ["@xsmall", "@small", "@medium", "@large", "@xlarge"],
        "top_models": ["claude/claude-fable-*"],
        "respect_pinned_models": True,
        "strand_causes": ["kept", "unclosed"],
        "rollout_cutoff": 1_600_000_000.0,
        "settle_grace_seconds": 120.0,
    }
    assert request["verdict"]["bead_id"] == "sase-1x4.6"
    assert request["last_turn_facts"]["live_owner"] is False
