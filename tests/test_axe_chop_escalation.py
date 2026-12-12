"""Escalation chop reconciliation and bounded strand policy tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import sase.scripts._escalation_chop_reconcile as reconcile_mod
import sase.scripts._escalation_chop_reserved as reserved_mod
import sase.scripts._escalation_chop_strand as strand_mod
import sase.scripts._escalation_chop_transitions as transitions_mod
import sase.scripts.sase_chop_escalation_chop as job
from sase.agent.escalation_facts import EscalationFacts
from sase.agent.escalation_publish import PublishedBoundary
from sase.agent.escalation_strand_facts import strand_eligibility
from sase.config.escalation import EscalationConfig
from sase.core.stranded_work_facade import StrandedWorkVerdict
from sase.scripts._escalation_chop_common import Counts


@pytest.mark.parametrize(
    ("outcome", "expected_state", "note"),
    [
        ("failed", "failed", "escalation failed: failed"),
        ("timeout", "failed", "escalation failed: timeout"),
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
        reconcile_mod,
        "find_named_agent",
        lambda *_args, **_kwargs: SimpleNamespace(
            is_done=True,
            outcome=outcome,
            name="answerer",
            artifacts_dir="/tmp/answerer",
        ),
    )
    monkeypatch.setattr(
        transitions_mod,
        "fail_incident",
        lambda incident_id, reason: (
            transitions.append((incident_id, reason))
            or {"incident": {**incident, "state": "failed", "reason": reason}}
        ),
    )
    monkeypatch.setattr(
        transitions_mod,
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

    counts = Counts()
    reconcile_mod._reconcile_one(incident, now=1_800_000_000.0, counts=counts)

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
    monkeypatch.setattr(
        reconcile_mod, "find_named_agent", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(
        transitions_mod,
        "fail_incident",
        lambda incident_id, reason: failed.append((incident_id, reason)),
    )

    counts = Counts()
    reconcile_mod._reconcile_one(incident, now=1_800_000_000.0, counts=counts)

    assert failed == [("inc-missing", "successor disappeared")]


def _reserved_incident() -> dict[str, object]:
    return {
        "incident_id": "inc-reserved",
        "trigger": "question",
        "state": "reserved",
        "successor": "",
        "predecessor": "demo",
        "staged_identity": "staged-1",
        "updated_at": "2026-01-01T00:00:00+00:00",
        "payload": {
            "questions_json": [{"question": "Ship it?"}],
            "predecessor_artifacts_dir": "/tmp/predecessor",
        },
    }


def test_reconcile_reserved_never_adopted_fail_variant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = _reserved_incident()
    monkeypatch.setattr(
        reserved_mod, "find_named_agent", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(reserved_mod, "_predecessor_turn_ended", lambda _dir: True)
    monkeypatch.setattr(reserved_mod, "_staged_still_carries", lambda _dir, _inc: False)
    monkeypatch.setattr(
        reserved_mod,
        "_reserved_settle_reason",
        lambda _dir: ("escalation never adopted", False),
    )
    transitions: list[tuple[str, str]] = []
    monkeypatch.setattr(
        transitions_mod,
        "fail_incident",
        lambda incident_id, reason: (
            transitions.append((incident_id, reason))
            or {"incident": {**incident, "state": "failed"}}
        ),
    )
    monkeypatch.setattr(
        reconcile_mod, "boundary_was_published", lambda _incident_id: False
    )
    monkeypatch.setattr(
        transitions_mod, "publish_boundary", lambda _incident, *, now: True
    )

    counts = Counts()
    assert (
        reconcile_mod._reconcile_one(incident, now=1_800_000_000.0, counts=counts)
        is False
    )
    assert transitions == [("inc-reserved", "escalation never adopted")]
    assert counts.failed == 1
    assert counts.cancelled == 0
    assert counts.errors == 0
    assert counts.boundaries == 1


def test_reconcile_reserved_never_adopted_cancel_variant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = _reserved_incident()
    monkeypatch.setattr(
        reserved_mod, "find_named_agent", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(reserved_mod, "_predecessor_turn_ended", lambda _dir: True)
    monkeypatch.setattr(reserved_mod, "_staged_still_carries", lambda _dir, _inc: False)
    monkeypatch.setattr(
        reserved_mod,
        "_reserved_settle_reason",
        lambda _dir: ("escalation stopped", True),
    )
    cancelled: list[tuple[str, str]] = []
    monkeypatch.setattr(
        transitions_mod,
        "cancel_incident",
        lambda incident_id, reason: (
            cancelled.append((incident_id, reason))
            or {"incident": {**incident, "state": "cancelled"}}
        ),
    )
    monkeypatch.setattr(
        reconcile_mod, "boundary_was_published", lambda _incident_id: False
    )
    monkeypatch.setattr(
        transitions_mod, "publish_boundary", lambda _incident, *, now: True
    )

    counts = Counts()
    assert (
        reconcile_mod._reconcile_one(incident, now=1_800_000_000.0, counts=counts)
        is False
    )
    assert cancelled == [("inc-reserved", "escalation stopped")]
    assert counts.cancelled == 1
    assert counts.failed == 0
    assert counts.errors == 0


def test_reconcile_reserved_defers_while_staged_carries_incident(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = _reserved_incident()
    monkeypatch.setattr(
        reserved_mod, "find_named_agent", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(reserved_mod, "_predecessor_turn_ended", lambda _dir: True)
    monkeypatch.setattr(reserved_mod, "_staged_still_carries", lambda _dir, _inc: True)

    counts = Counts()
    assert (
        reconcile_mod._reconcile_one(incident, now=1_800_000_000.0, counts=counts)
        is False
    )
    assert counts.deferred == 1
    assert counts.failed == 0
    assert counts.cancelled == 0


def test_reconcile_lost_successor_fails_and_publishes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    artifacts = tmp_path / "dead-agent"
    artifacts.mkdir()
    (artifacts / "agent_meta.json").write_text('{"name": "dead-agent"}\n')
    incident = {
        "incident_id": "inc-lost",
        "trigger": "question",
        "state": "launched",
        "successor": "dead-agent",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    monkeypatch.setattr(
        reconcile_mod,
        "find_named_agent",
        lambda *_args, **_kwargs: SimpleNamespace(
            is_done=False,
            outcome=None,
            name="dead-agent",
            artifacts_dir=str(artifacts),
        ),
    )
    monkeypatch.setattr(
        "sase.agent.names._common.is_process_alive", lambda _meta, _dir: False
    )
    monkeypatch.setattr(
        "sase.agent.escalation_lineage.read_escalation_lineage", lambda _path: None
    )
    transitions: list[tuple[str, str]] = []
    monkeypatch.setattr(
        transitions_mod,
        "fail_incident",
        lambda incident_id, reason: (
            transitions.append((incident_id, reason))
            or {"incident": {**incident, "state": "failed"}}
        ),
    )
    monkeypatch.setattr(
        transitions_mod, "publish_boundary", lambda _incident, *, now: True
    )

    counts = Counts()
    assert (
        reconcile_mod._reconcile_one(incident, now=1_800_000_000.0, counts=counts)
        is False
    )
    assert transitions == [("inc-lost", "successor lost")]
    assert counts.failed == 1
    assert counts.errors == 0


def test_reconcile_crash_further_down_chain_uses_newest_member(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = {
        "incident_id": "inc-chain",
        "trigger": "question",
        "state": "launched",
        "successor": "first-esc",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    first = SimpleNamespace(
        is_done=True, outcome=None, name="first-esc", artifacts_dir="/tmp/first"
    )
    newest = SimpleNamespace(
        is_done=True, outcome="failed", name="second-esc", artifacts_dir="/tmp/second"
    )
    monkeypatch.setattr(
        reconcile_mod, "find_named_agent", lambda *_args, **_kwargs: first
    )
    monkeypatch.setattr(
        reconcile_mod, "resolve_chain_head", lambda _incident, _s: newest
    )
    transitions: list[tuple[str, str]] = []
    monkeypatch.setattr(
        transitions_mod,
        "fail_incident",
        lambda incident_id, reason: (
            transitions.append((incident_id, reason))
            or {"incident": {**incident, "state": "failed"}}
        ),
    )
    monkeypatch.setattr(
        transitions_mod, "publish_boundary", lambda _incident, *, now: True
    )

    counts = Counts()
    assert (
        reconcile_mod._reconcile_one(incident, now=1_800_000_000.0, counts=counts)
        is False
    )
    assert transitions == [("inc-chain", "failed")]
    assert counts.failed == 1
    assert counts.errors == 0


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


def _runtime(tmp_path: Path) -> SimpleNamespace:
    def emit_summary(fields: dict[str, int], *, reason: str | None) -> SimpleNamespace:
        return SimpleNamespace(fields=fields, reason=reason, status="ok")

    return SimpleNamespace(
        context=SimpleNamespace(state_dir=str(tmp_path)),
        log=SimpleNamespace(warning=lambda _message: None),
        emit_summary=emit_summary,
    )


def test_disabled_chop_fails_unsubmitted_reservation_and_still_reconciles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    incident = {
        "incident_id": "inc-disabled",
        "trigger": "strand",
        "state": "reserved",
        "successor": "escalation-inc-disabled",
        "staged_identity": "strand:inc-disabled",
        "updated_at": "2026-01-01T00:00:00+00:00",
        "payload": {"project": "demo", "bead_id": "sase-demo.1"},
    }
    failures: list[tuple[str, str]] = []
    monkeypatch.setattr(reconcile_mod, "list_incidents", lambda: [incident])
    monkeypatch.setattr(reconcile_mod, "_proc_for_incident", lambda _incident: None)
    monkeypatch.setattr(
        reconcile_mod, "find_named_agent", lambda *_args, **_kwargs: None
    )
    for module in (job, reconcile_mod):
        monkeypatch.setattr(
            module,
            "get_escalation_config",
            lambda: SimpleNamespace(strand_chop_enabled=False),
        )
    monkeypatch.setattr(
        transitions_mod,
        "fail_incident",
        lambda incident_id, reason: (
            failures.append((incident_id, reason))
            or {"incident": {**incident, "state": "failed", "reason": reason}}
        ),
    )
    monkeypatch.setattr(
        transitions_mod, "publish_boundary", lambda *_args, **_kwargs: False
    )
    monkeypatch.setattr(job, "_persist_cursor", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        job,
        "enabled_project_store_snapshots",
        lambda: (_ for _ in ()).throw(AssertionError("disabled chop scanned projects")),
    )

    result = job._run_locked(_runtime(tmp_path))

    assert failures == [("inc-disabled", "strand recovery disabled")]
    assert result.reason == "strand_recovery_disabled"
    assert result.fields["failed"] == 1
    assert result.fields["submission_attempts"] == 0


def test_first_enabled_pass_arms_cutoff_without_launching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot = SimpleNamespace(origin=SimpleNamespace(project_key="demo"))
    monkeypatch.setattr(reconcile_mod, "list_incidents", lambda: [])
    monkeypatch.setattr(job, "reconcile_incidents", lambda **_kwargs: None)
    monkeypatch.setattr(
        job,
        "get_escalation_config",
        lambda: SimpleNamespace(strand_chop_enabled=True),
    )
    monkeypatch.setattr(job, "enabled_project_store_snapshots", lambda: [snapshot])
    monkeypatch.setattr(
        job, "arm_strand_rollout_cutoff", lambda *_args, **_kwargs: (1.0, True)
    )
    monkeypatch.setattr(job, "_persist_cursor", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        job,
        "eligibility_ledger_view",
        lambda: (_ for _ in ()).throw(
            AssertionError("cutoff arming must return first")
        ),
    )

    result = job._run_locked(_runtime(tmp_path))

    assert result.reason == "rollout_cutoff_armed"
    assert result.fields["submission_attempts"] == 0


def test_chop_submits_at_most_one_strand_candidate_per_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot = SimpleNamespace(origin=SimpleNamespace(project_key="demo"))
    verdicts = (
        StrandedWorkVerdict("sase-demo.1", "phase", "stranded", reason="kept"),
        StrandedWorkVerdict("sase-demo.2", "phase", "stranded", reason="unclosed"),
    )
    submitted: list[str] = []
    monkeypatch.setattr(reconcile_mod, "list_incidents", lambda: [])
    monkeypatch.setattr(job, "reconcile_incidents", lambda **_kwargs: None)
    monkeypatch.setattr(
        job,
        "get_escalation_config",
        lambda: SimpleNamespace(strand_chop_enabled=True),
    )
    monkeypatch.setattr(job, "enabled_project_store_snapshots", lambda: [snapshot])
    monkeypatch.setattr(
        job, "arm_strand_rollout_cutoff", lambda *_args, **_kwargs: (1.0, False)
    )
    monkeypatch.setattr(job, "eligibility_ledger_view", lambda: {"incidents": []})
    monkeypatch.setattr(
        job, "collect_stranded_work_input", lambda *_args, **_kwargs: {}
    )
    monkeypatch.setattr(
        job,
        "reduce_stranded_work",
        lambda _facts: SimpleNamespace(verdicts=verdicts),
    )
    monkeypatch.setattr(
        job,
        "strand_eligibility",
        lambda *_args, **_kwargs: ({"eligible": True, "episode_key": {}}, object()),
    )

    def submit(_project, verdict, _eligibility, _facts, *, counts, now):
        submitted.append(verdict.bead_id)
        counts.submission_attempts += 1
        counts.submitted += 1
        return True

    monkeypatch.setattr(job, "reserve_and_launch", submit)

    result = job._run_locked(_runtime(tmp_path))

    assert submitted == ["sase-demo.1"]
    assert result.fields["submission_attempts"] == 1


def test_reconcile_outcome_is_not_a_chop_error(monkeypatch: pytest.MonkeyPatch) -> None:
    from sase.scripts._escalation_chop_state import EscalationChopCursor

    incidents = [
        {
            "incident_id": "inc-ok",
            "trigger": "question",
            "state": "failed",
            "updated_at": "2026-01-01T00:00:00+00:00",
        },
    ]
    monkeypatch.setattr(reconcile_mod, "list_incidents", lambda: incidents)
    monkeypatch.setattr(reconcile_mod, "boundary_was_published", lambda _id: True)
    counts = Counts()
    reconcile_mod.reconcile_incidents(
        now=1_800_000_000.0,
        deadline=__import__("time").monotonic() + 5,
        counts=counts,
        cursor=EscalationChopCursor(),
    )
    assert counts.errors == 0

    def _boom(_incident, *, now, counts):
        raise RuntimeError("bad incident")

    monkeypatch.setattr(reconcile_mod, "_reconcile_one", _boom)
    counts = Counts()
    reconcile_mod.reconcile_incidents(
        now=1_800_000_000.0,
        deadline=__import__("time").monotonic() + 5,
        counts=counts,
        cursor=EscalationChopCursor(),
    )
    assert counts.errors == 1
    assert counts.failed == 0


def test_reconcile_cursor_makes_progress(monkeypatch: pytest.MonkeyPatch) -> None:
    import time as _time

    from sase.scripts._escalation_chop_state import EscalationChopCursor

    incidents = [
        {"incident_id": f"inc-{index}", "state": "resolved"} for index in range(5)
    ]
    monkeypatch.setattr(reconcile_mod, "list_incidents", lambda: incidents)
    cursor = EscalationChopCursor()
    counts = Counts()
    reconcile_mod.reconcile_incidents(
        now=1_800_000_000.0,
        deadline=_time.monotonic() + 5,
        counts=counts,
        cursor=cursor,
    )
    assert cursor.incident_after == "inc-4"

    cursor.incident_after = "inc-1"
    seen: list[str] = []
    real_reconcile = reconcile_mod._reconcile_one

    def _record(incident, *, now, counts):
        seen.append(str(incident.get("incident_id")))
        return real_reconcile(incident, now=now, counts=counts)

    monkeypatch.setattr(reconcile_mod, "_reconcile_one", _record)
    counts = Counts()
    reconcile_mod.reconcile_incidents(
        now=1_800_000_000.0,
        deadline=_time.monotonic() + 5,
        counts=counts,
        cursor=cursor,
    )
    assert seen[0] == "inc-2"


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
        "top_models": ["claude/claude-fable-*"],
        "respect_pinned_models": True,
        "strand_causes": ["kept", "unclosed"],
        "rollout_cutoff": 1_600_000_000.0,
        "settle_grace_seconds": 120.0,
    }
    assert request["verdict"]["bead_id"] == "sase-1x4.6"
    assert request["last_turn_facts"]["live_owner"] is False
