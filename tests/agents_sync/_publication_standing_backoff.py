"""Backoff, grace, and escalation tests for standing publication alerts."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.agents_sync import _commit_publication_queue as publication_queue
from sase.agents_sync import (
    _publication_job_run as job_run,
    _publication_job_shared as job_shared,
    publication_job,
    publication_standing,
)
from sase.agents_sync._commit_publication_types import CommitPublicationOutcome
from tests._conftest_environment import redirect_sase_home
from tests.agents_sync._publication_job_helpers import publication_item
from tests.agents_sync._publication_standing_helpers import (
    freeze_clock,
    run_one_project,
    standing_rows,
)


def test_twenty_ticks_of_one_failure_report_once_with_true_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    clock = freeze_clock(monkeypatch)
    item = publication_item("alice.athena.worker", "a" * 40, created_at=1)
    bells: list[str] = []
    monkeypatch.setattr(
        job_run,
        "ring_publication_doorbell",
        lambda key, _hint=None: bells.append(key),
    )
    drains = {"calls": 0}

    def timeout_drain(_key, _selected, **_kwargs):
        drains["calls"] += 1
        return CommitPublicationOutcome(
            error="agent-hood publication did not complete within 120s",
            failure_scope="repository",
        )

    run_one_project(monkeypatch, tmp_path, queue_items=(item,), drain=timeout_drain)

    diagnostics_total = 0
    for tick in range(20):
        # One skipped tick during pending grace must not count as another
        # failure. Advance past each retry deadline so the third real failure
        # opens the alert; later skipped ticks maintain the opened alert.
        clock[0] += 10.0 if tick == 1 else (121.0 if tick in {2, 3} else 1.0)
        summary = publication_job.run_publication_job(work_budget_seconds=10)
        diagnostics_total += len(summary.diagnostics)
        if tick == 3:
            assert summary.errors == 0
            assert summary.standing_report == ["proj:opened:drain_timeout:attempt3"]
        else:
            assert summary.errors == 0, f"tick {tick} must stay silent"
            assert summary.diagnostics == []
            assert summary.standing_report == []
        assert summary.standing == (1 if tick >= 3 else 0)

    # One notification; pending grace skips do not count as failures, while
    # later backoff ticks maintain the opened alert. Transitions do not become
    # axe errors or warning diagnostics.
    assert diagnostics_total == 0
    assert bells == []
    rows = standing_rows()
    assert len(rows) == 1
    assert rows[0].plus_one_count == 0
    alerts = publication_standing.load_standing_alerts()
    assert len(alerts) == 1
    [stored] = alerts.values()
    assert stored.failure_kind == "drain_timeout"
    assert stored.attempts == 19
    assert stored.last_seen > stored.first_seen
    # Three due failures drained; the pending skip and opened-alert backoff
    # ticks skipped the drain.
    assert drains["calls"] == 3


def test_backoff_skips_drain_and_doorbell_until_due(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    clock = freeze_clock(monkeypatch)
    item = publication_item("alice.athena.worker", "a" * 40, created_at=1)
    bells: list[str] = []
    monkeypatch.setattr(
        job_run,
        "ring_publication_doorbell",
        lambda key, _hint=None: bells.append(key),
    )
    drains = {"calls": 0}

    def failing_drain(_key, _selected, **_kwargs):
        drains["calls"] += 1
        return CommitPublicationOutcome(
            error="git push failed: boom", failure_scope="repository"
        )

    run_one_project(monkeypatch, tmp_path, queue_items=(item,), drain=failing_drain)

    first = publication_job.run_publication_job(work_budget_seconds=10)
    assert first.errors == 0
    assert drains["calls"] == 1

    clock[0] += 10.0
    second = publication_job.run_publication_job(work_budget_seconds=10)
    assert second.errors == 0
    assert drains["calls"] == 1
    assert second.project_stats["proj"]["last_outcome"] == "standing_backoff"
    alerts = publication_standing.load_standing_alerts()
    assert len(alerts) == 1
    [blocked] = alerts.values()
    assert blocked.attempts == 1

    clock[0] += 121.0
    third = publication_job.run_publication_job(work_budget_seconds=10)
    assert third.errors == 0
    assert drains["calls"] == 2
    assert third.project_stats["proj"]["last_outcome"] != "standing_backoff"
    [retried] = publication_standing.load_standing_alerts().values()
    assert retried.attempts == 2

    assert bells == []


def test_signature_change_restarts_pending_grace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    clock = freeze_clock(monkeypatch)
    item = publication_item("alice.athena.worker", "a" * 40, created_at=1)
    failures = ["git push failed: boom"]

    def flapping_drain(_key, _selected, **_kwargs):
        return CommitPublicationOutcome(error=failures[0], failure_scope="repository")

    run_one_project(monkeypatch, tmp_path, queue_items=(item,), drain=flapping_drain)

    publication_job.run_publication_job(work_budget_seconds=10)

    # Advance past the first alert's backoff so the next tick drains again.
    clock[0] += 61.0
    failures[0] = "connection reset by peer"
    second = publication_job.run_publication_job(work_budget_seconds=10)
    # A new cause gets its own quiet grace; the old pending cause disappears.
    assert second.errors == 0
    assert second.standing_report == []
    alerts = publication_standing.load_standing_alerts()
    assert len(alerts) == 1
    [stored] = alerts.values()
    assert "connection reset" in stored.detail
    assert not stored.opened
    assert standing_rows() == []


def test_seven_minute_self_healing_failure_never_opens_a_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    clock = freeze_clock(monkeypatch)
    item = publication_item("alice.athena.worker", "a" * 40, created_at=1)
    queue = [item]
    failing = {"value": True}

    def sometimes_failing_drain(_key, selected, **_kwargs):
        if failing["value"]:
            return CommitPublicationOutcome(
                error="git push failed: boom", failure_scope="repository"
            )
        queue.clear()
        return CommitPublicationOutcome(drained=len(selected), published=True)

    run_one_project(
        monkeypatch, tmp_path, queue_items=tuple(queue), drain=sometimes_failing_drain
    )
    monkeypatch.setattr(
        job_shared, "active_agent_publications", lambda _key: tuple(queue)
    )

    first = publication_job.run_publication_job(work_budget_seconds=10)
    assert first.errors == 0
    assert first.standing == 0
    assert standing_rows() == []
    [pending] = publication_standing.load_standing_alerts().values()
    assert not pending.opened

    failing["value"] = False
    clock[0] += 7 * 60
    recovered = publication_job.run_publication_job(work_budget_seconds=10)
    assert recovered.errors == 0
    assert recovered.standing == 0
    assert recovered.standing_report == []
    assert publication_standing.load_standing_alerts() == {}
    assert standing_rows(include_dismissed=True) == []


def test_clean_pass_clears_without_a_new_unread_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    clock = freeze_clock(monkeypatch)
    item = publication_item("alice.athena.worker", "a" * 40, created_at=1)
    calls = {"drain": 0, "fail": True}

    def sometimes_failing_drain(_key, selected, **_kwargs):
        calls["drain"] += 1
        if calls["fail"]:
            return CommitPublicationOutcome(
                error="git push failed: boom", failure_scope="repository"
            )
        return CommitPublicationOutcome(drained=len(selected), published=True)

    queue = [item]
    run_one_project(
        monkeypatch, tmp_path, queue_items=tuple(queue), drain=sometimes_failing_drain
    )
    # Drain removes the item on success so the next pass is clean.
    original = sometimes_failing_drain

    def draining_drain(key, selected, **kwargs):
        outcome = original(key, selected, **kwargs)
        if not calls["fail"]:
            queue.clear()
        return outcome

    monkeypatch.setattr(
        publication_queue, "drain_selected_agent_publications", draining_drain
    )
    monkeypatch.setattr(
        job_shared, "active_agent_publications", lambda _key: tuple(queue)
    )

    summaries = []
    for _ in range(3):
        summaries.append(publication_job.run_publication_job(work_budget_seconds=10))
        clock[0] += 121.0
    assert summaries[-1].errors == 0
    assert summaries[-1].standing_report == ["proj:opened:drain_error:attempt3"]
    assert len(standing_rows()) == 1

    calls["fail"] = False
    # Advance past the backoff so the clean tick actually drains.
    clock[0] += 241.0
    second = publication_job.run_publication_job(work_budget_seconds=10)
    assert second.errors == 0
    assert second.diagnostics == []
    assert publication_standing.load_standing_alerts() == {}
    # Cleared appends its note and dismisses the live row.
    rows = standing_rows(include_dismissed=True)
    assert len(rows) == 1
    assert rows[0].plus_one_count == 1
    assert rows[0].dismissed


def test_escalates_once_after_24h_then_stays_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    clock = freeze_clock(monkeypatch)
    item = publication_item("alice.athena.worker", "a" * 40, created_at=1)
    monkeypatch.setattr(
        job_run,
        "ring_publication_doorbell",
        lambda key, _hint=None: None,
    )

    def failing_drain(_key, _selected, **_kwargs):
        return CommitPublicationOutcome(
            error="agents sync lock is busy", failure_scope="repository"
        )

    run_one_project(monkeypatch, tmp_path, queue_items=(item,), drain=failing_drain)

    first = publication_job.run_publication_job(work_budget_seconds=10)
    assert first.errors == 0

    clock[0] += 86_401.0
    opened = publication_job.run_publication_job(work_budget_seconds=10)
    assert opened.errors == 0
    assert opened.standing_report == ["proj:opened:lock_busy:attempt2"]

    clock[0] += 121.0
    escalated = publication_job.run_publication_job(work_budget_seconds=10)
    assert escalated.errors == 0
    assert escalated.standing_report == ["proj:escalated:lock_busy:attempt3"]
    rows = standing_rows()
    assert len(rows) == 1
    assert rows[0].plus_one_count == 1

    clock[0] += 3_600.0
    quiet = publication_job.run_publication_job(work_budget_seconds=10)
    assert quiet.errors == 0
    assert quiet.standing_report == []
    assert len(standing_rows()) == 1
