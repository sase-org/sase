"""Escalation chop strand policy: finished successors, forwarding, and eligibility."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import sase.scripts._escalation_chop_reconcile as reconcile_mod
import sase.scripts._escalation_chop_strand as strand_mod
from sase.agent.escalation_facts import EscalationFacts
from sase.agent.escalation_strand_facts import strand_eligibility
from sase.config.escalation import EscalationConfig
from sase.core.stranded_work_facade import StrandedWorkVerdict
from sase.scripts._escalation_chop_common import Counts
from tests._axe_chop_escalation_helpers import patch_member_facts


def _strand_incident() -> dict[str, object]:
    return {
        "incident_id": "inc-strand-done",
        "trigger": "strand",
        "state": "launched",
        "successor": "escalation-inc-strand-done",
        "to_rung": "@xlarge",
        "updated_at": "2026-01-01T00:00:00+00:00",
        "payload": {"project": "demo", "bead_id": "sase-demo.1"},
    }


def _reconcile_finished_strand(
    monkeypatch: pytest.MonkeyPatch,
    *,
    verdict: StrandedWorkVerdict | None,
) -> tuple[list[dict[str, object]], Counts]:
    incident = _strand_incident()
    successor = SimpleNamespace(
        is_done=True,
        outcome="completed",
        name="escalation-inc-strand-done",
        artifacts_dir="/tmp/escalation-inc-strand-done",
    )
    events: list[dict[str, object]] = []
    monkeypatch.setattr(reconcile_mod, "_proc_for_incident", lambda _incident: None)
    monkeypatch.setattr(
        reconcile_mod, "find_named_agent", lambda *_args, **_kwargs: successor
    )
    monkeypatch.setattr(
        reconcile_mod, "resolve_chain_head", lambda _incident, _successor: successor
    )
    patch_member_facts(monkeypatch)
    monkeypatch.setattr(
        "sase.bead.store_locator.canonical_beads_dir_for_project",
        lambda _project: Path("/tmp/beads"),
    )
    monkeypatch.setattr(
        reconcile_mod,
        "collect_stranded_work_input",
        lambda *_args, **_kwargs: {"bead_id": "sase-demo.1"},
    )
    monkeypatch.setattr(
        reconcile_mod,
        "reduce_stranded_work",
        lambda _facts: SimpleNamespace(verdicts=() if verdict is None else (verdict,)),
    )
    monkeypatch.setattr(
        "sase.agent.escalation_lineage.read_escalation_lineage",
        lambda _path: SimpleNamespace(incident_id="inc-strand-done", trigger="strand"),
    )
    monkeypatch.setattr(
        reconcile_mod,
        "apply_incident_event",
        lambda event, **_kwargs: (
            events.append(dict(event))
            or {
                "incident": {
                    **incident,
                    "state": "forwarded"
                    if event.get("event") == "forward"
                    else "resolved",
                }
            }
        ),
    )

    counts = Counts()
    reconcile_mod._reconcile_one(incident, now=1_800_000_000.0, counts=counts)
    return events, counts


def test_finished_strand_successor_resolves_when_leaf_is_no_longer_stranded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events, counts = _reconcile_finished_strand(monkeypatch, verdict=None)

    assert events[0]["event"] == "resolve"
    assert events[0]["incident_id"] == "inc-strand-done"
    assert counts.reconciled == 1
    assert counts.forwarded == 0


@pytest.mark.parametrize(
    "state", ["unknown", "settling", "owned", "delegated", "blocked"]
)
def test_finished_strand_successor_defers_while_the_leaf_is_open(
    monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    events, counts = _reconcile_finished_strand(
        monkeypatch,
        verdict=StrandedWorkVerdict(bead_id="sase-demo.1", kind="phase", state=state),
    )

    assert events == []
    assert (counts.deferred, counts.reconciled, counts.forwarded) == (1, 0, 0)


def test_finished_strand_successor_forwards_when_leaf_restrands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events, counts = _reconcile_finished_strand(
        monkeypatch,
        verdict=StrandedWorkVerdict(
            bead_id="sase-demo.1",
            kind="phase",
            state="stranded",
            reason="kept",
            last_turn="escalation-inc-strand-done",
            last_turn_artifact_dir="/tmp/escalation-inc-strand-done",
        ),
    )

    assert events[0]["event"] == "forward"
    assert events[0]["incident_id"] == "inc-strand-done"
    assert events[0]["category"] == "stranded"
    assert events[0]["reason"] == "already escalated to @xlarge"
    assert counts.forwarded == 1
    assert counts.reconciled == 0


def test_restranded_strand_successor_forwards_instead_of_escalating_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = {"incident_id": "inc-strand", "state": "launched", "to_rung": "@xlarge"}
    captured: list[dict[str, object]] = []
    monkeypatch.setattr(
        "sase.agent.escalation_lineage.read_escalation_lineage",
        lambda _path: SimpleNamespace(incident_id="inc-strand", trigger="strand"),
    )
    monkeypatch.setattr(strand_mod, "incident_by_id", lambda _incident_id: incident)
    monkeypatch.setattr(
        strand_mod,
        "apply_incident_event",
        lambda event, **_kwargs: captured.append(dict(event)),
    )

    counts = Counts()
    forwarded = strand_mod.forward_restranded(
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
        "top_models": [
            "claude/claude-fable-*",
            "agy/gemini-4-carbon-high",
        ],
        "respect_pinned_models": True,
        "strand_causes": ["kept", "unclosed"],
        "rollout_cutoff": 1_600_000_000.0,
        "settle_grace_seconds": 120.0,
    }
    assert request["verdict"]["bead_id"] == "sase-1x4.6"
    assert request["last_turn_facts"]["live_owner"] is False


def test_plan_code_mirror_coder_below_floor_is_eligible(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A mirrored plan→code tie must judge the below-floor coder, not the planner."""
    import json

    from sase.agent import escalation_strand_facts as facts_module

    planner_dir = tmp_path / "sase-1zk.8--plan"
    coder_dir = tmp_path / "sase-1zk.8--code"
    planner_dir.mkdir(parents=True)
    coder_dir.mkdir(parents=True)
    # Planner mirrored the coder's finish, but ran on the floor rung.
    (planner_dir / "agent_meta.json").write_text(
        json.dumps({"model_alias": "@xlarge"}), encoding="utf-8"
    )
    (coder_dir / "agent_meta.json").write_text(
        json.dumps({"model_alias": "@medium"}), encoding="utf-8"
    )
    (coder_dir / "done.json").write_text(
        json.dumps({"outcome": "completed"}), encoding="utf-8"
    )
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
    monkeypatch.setattr(facts_module, "recovery_in_flight", lambda _path: False)
    verdict = StrandedWorkVerdict(
        bead_id="sase-1zk.8",
        kind="phase",
        state="stranded",
        reason="kept",
        last_turn="sase-1zk.8--code",
        last_turn_artifact_dir=str(coder_dir),
        since=1_700_000_000.0,
    )

    result, returned_facts = strand_eligibility(
        "sase",
        verdict,
        now=1_800_000_000.0,
        rollout_cutoff=1_600_000_000.0,
        ledger={"incidents": []},
    )

    assert returned_facts is facts
    assert result["eligible"] is True
    assert result.get("reason") != "at_or_above_floor"
