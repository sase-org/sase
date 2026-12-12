"""Escalation chop pass tests: rollout gating and the per-pass submission bound."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import sase.scripts._escalation_chop_reconcile as reconcile_mod
import sase.scripts._escalation_chop_transitions as transitions_mod
import sase.scripts.sase_chop_escalation_chop as job
from sase.core.stranded_work_facade import StrandedWorkVerdict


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
