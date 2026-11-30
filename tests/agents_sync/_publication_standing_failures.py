"""Failure kinds, store robustness, and row-scoped standing alert tests."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.agents_sync import _commit_publication_queue as publication_queue
from sase.agents_sync import (
    _publication_job_drain as job_drain,
    _publication_job_run as job_run,
    _publication_job_shared as job_shared,
    _publication_standing_notifications as standing_notifications,
    _publication_standing_store as standing_store,
    publication_doorbell,
    publication_job,
    publication_standing,
)
from sase.agents_sync._commit_publication_types import CommitPublicationOutcome
from sase.agents_sync.models import SyncOutcome
from tests._conftest_environment import redirect_sase_home
from tests.agents_sync._publication_job_helpers import (
    configure_single_project_job,
    publication_item,
    publication_target,
)
from tests.agents_sync._publication_standing_helpers import (
    freeze_clock,
    run_one_project,
    standing_rows,
)


def _selection_job(monkeypatch: pytest.MonkeyPatch, outcome: SyncOutcome) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(
        job_run,
        "list_project_records",
        lambda *_a, **_k: [
            SimpleNamespace(
                project_name="proj", workspace_dir="/tmp/proj", is_project=True
            )
        ],
    )
    target = publication_target(Path("/tmp/standing-kind"))
    monkeypatch.setattr(
        job_run,
        "resolve_sync_targets",
        lambda _keys: SimpleNamespace(targets=(target,), outcomes=(outcome,)),
    )
    monkeypatch.setattr(job_shared, "active_agent_publications", lambda _k: ())
    monkeypatch.setattr(job_shared, "list_referenced_by_requests", lambda *_a, **_k: ())


@pytest.mark.parametrize(
    ("scenario", "expected_kind", "expected_outcome"),
    [
        ("selection_error", "selection_error", "idle"),
        ("target_unavailable", "target_unavailable", "target_unavailable"),
        ("drain_timeout", "drain_timeout", "repository_error"),
        ("drain_error", "drain_error", "error"),
        ("charged_item", "charged_item_error", "hood_error"),
        ("artifact_link", "artifact_link_error", "link_error"),
        ("referenced_by", "referenced_by_error", "referenced_by_error"),
        ("heartbeat_write", "heartbeat_write", "idle"),
    ],
)
def test_each_failure_kind_opens_its_own_standing_alert(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
    expected_kind: str,
    expected_outcome: str,
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    clock = freeze_clock(monkeypatch)
    monkeypatch.setattr(
        job_run,
        "ring_publication_doorbell",
        lambda key, _hint=None: None,
    )

    if scenario == "selection_error":
        _selection_job(
            monkeypatch, SyncOutcome("proj", "Project", error="selection boom")
        )
    elif scenario == "target_unavailable":
        monkeypatch.setattr(
            job_run,
            "list_project_records",
            lambda *_a, **_k: [
                SimpleNamespace(
                    project_name="proj", workspace_dir="/tmp/proj", is_project=True
                )
            ],
        )
        monkeypatch.setattr(
            job_run,
            "resolve_sync_targets",
            lambda _keys: SimpleNamespace(
                targets=(),
                outcomes=(
                    SyncOutcome(
                        "proj",
                        "Project",
                        skip_reason="agents sidecar is disabled",
                    ),
                ),
            ),
        )
        item = publication_item("alice.athena.worker", "a" * 40, created_at=1)
        monkeypatch.setattr(job_shared, "active_agent_publications", lambda _k: (item,))
        monkeypatch.setattr(
            job_shared, "list_referenced_by_requests", lambda *_a, **_k: ()
        )
    elif scenario == "heartbeat_write":
        target = publication_target(tmp_path)
        configure_single_project_job(monkeypatch, target)
        monkeypatch.setattr(job_shared, "active_agent_publications", lambda _k: ())
        monkeypatch.setattr(
            job_shared, "list_referenced_by_requests", lambda *_a, **_k: ()
        )
        monkeypatch.setattr(
            job_run,
            "write_publication_heartbeat",
            lambda _stats: (_ for _ in ()).throw(RuntimeError("disk full")),
        )
    else:
        item = publication_item("alice.athena.worker", "a" * 40, created_at=1)
        target = publication_target(tmp_path)
        configure_single_project_job(monkeypatch, target)
        monkeypatch.setattr(job_shared, "active_agent_publications", lambda _k: (item,))
        monkeypatch.setattr(
            job_shared, "list_referenced_by_requests", lambda *_a, **_k: ()
        )
        if scenario == "drain_timeout":

            def drain(_key, _selected, **_kwargs):
                return CommitPublicationOutcome(
                    error="agent-hood publication did not complete within 120s",
                    failure_scope="repository",
                )

            monkeypatch.setattr(
                publication_queue, "drain_selected_agent_publications", drain
            )
        elif scenario == "drain_error":

            def drain(_key, _selected, **_kwargs):
                raise RuntimeError("git push failed: boom")

            monkeypatch.setattr(
                publication_queue, "drain_selected_agent_publications", drain
            )
        elif scenario == "charged_item":

            def drain(_key, _selected, **_kwargs):
                return CommitPublicationOutcome(error="withheld row failed")

            monkeypatch.setattr(
                publication_queue, "drain_selected_agent_publications", drain
            )
        elif scenario == "artifact_link":
            monkeypatch.setattr(job_shared, "active_agent_publications", lambda _k: ())
            hint = {
                "local_agent": "worker",
                "global_agent": "alice.athena.worker",
                "primary_revision": "a" * 40,
                "run_id": "run-1",
                "link_outbox_agent_name": "alice.athena.worker",
            }
            publication_doorbell.ring_publication_doorbell("proj", hint)
            monkeypatch.setattr(
                job_drain,
                "resolve_machine_artifact_link_store",
                lambda *_a, **_k: object(),
            )

            def drain_links(**_kwargs):
                raise RuntimeError("link store unavailable")

            monkeypatch.setattr(job_drain, "drain_artifact_link_outbox", drain_links)
        elif scenario == "referenced_by":
            monkeypatch.setattr(job_shared, "active_agent_publications", lambda _k: ())

            def refby_items(_key, **_kwargs):
                return [object()]

            monkeypatch.setattr(job_shared, "list_referenced_by_requests", refby_items)
            import sase.agents_sync.referenced_by_publication as refby_pub

            def drain_refby(_target, **_kwargs):
                raise RuntimeError("boom")

            monkeypatch.setattr(refby_pub, "drain_referenced_by_requests", drain_refby)

    summaries = []
    for _ in range(3):
        # Each pass must reach the retry deadline to count as a new failure;
        # skipped pending-grace ticks no longer open the alert.
        clock[0] += 121.0
        summaries.append(publication_job.run_publication_job(work_budget_seconds=10))
    first_summary, _, summary = summaries

    assert summary.errors == 0
    assert len(summary.standing_report) == 1
    expected_owner = "*publisher*" if scenario == "heartbeat_write" else "proj"
    assert summary.standing_report[0].startswith(
        f"{expected_owner}:opened:{expected_kind}:attempt3"
    )
    if scenario != "heartbeat_write":
        assert first_summary.project_stats["proj"]["last_outcome"] == expected_outcome
    alerts = publication_standing.load_standing_alerts()
    if scenario == "heartbeat_write":
        assert len(alerts) == 1
        [stored] = alerts.values()
        assert stored.project == "*publisher*"
        assert stored.failure_kind == expected_kind
    else:
        assert len(alerts) == 1
        [stored] = alerts.values()
        assert stored.project == "proj"
        assert stored.failure_kind == expected_kind
    assert stored.opened


def test_corrupt_store_fails_open_and_is_quarantined(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    freeze_clock(monkeypatch)
    path = standing_store._standing_alerts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json at all", encoding="utf-8")
    item = publication_item("alice.athena.worker", "a" * 40, created_at=1)

    def failing_drain(_key, _selected, **_kwargs):
        return CommitPublicationOutcome(
            error="git push failed: boom", failure_scope="repository"
        )

    run_one_project(monkeypatch, tmp_path, queue_items=(item,), drain=failing_drain)

    summary = publication_job.run_publication_job(work_budget_seconds=10)

    assert summary.errors == 0
    assert tuple(path.parent.glob("standing_alerts.json.corrupt-*"))
    alerts = publication_standing.load_standing_alerts()
    assert len(alerts) == 1


def test_legacy_standing_store_rows_load_as_already_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    path = standing_store._standing_alerts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": publication_standing.STANDING_ALERTS_SCHEMA_VERSION,
                "alerts": {
                    "proj\u0000sig": {
                        "project": "proj",
                        "signature": "sig",
                        "failure_kind": "drain_error",
                        "error_class": "other",
                        "detail": "git push failed",
                        "attempts": 4,
                        "first_seen": 1_000.0,
                        "last_seen": 1_300.0,
                        "last_reported": 1_000.0,
                        "escalated": False,
                        "next_attempt_at": 1_360.0,
                        "project_scoped": True,
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    [loaded] = publication_standing.load_standing_alerts().values()
    assert loaded.opened
    assert publication_standing.save_standing_alerts({("proj", "sig"): loaded})
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["alerts"]["proj\u0000sig"]["opened"] is True


def test_clear_dismissal_failure_logs_once_and_fails_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from sase.notifications import store as notification_store

    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    alert = standing_store.StoredStandingAlert(
        project="proj",
        signature="sig",
        failure_kind="drain_error",
        error_class="other",
        detail="git push failed",
        attempts=3,
        first_seen=1_000.0,
        last_seen=1_020.0,
        last_reported=1_020.0,
        escalated=False,
        next_attempt_at=1_260.0,
        project_scoped=True,
        opened=True,
    )
    standing_notifications._upsert_alert_notification(
        "proj", alert, "opened", "1970-01-01T00:16:40+00:00"
    )

    def fail_dismissal(_ids):
        raise OSError("notification store unavailable")

    monkeypatch.setattr(notification_store, "mark_many_dismissed", fail_dismissal)
    caplog.set_level("WARNING", logger=standing_notifications.log.name)
    standing_notifications._append_cleared_plus_one(
        "proj", alert, "1970-01-01T00:17:00+00:00"
    )

    assert len(caplog.records) == 1
    [row] = standing_rows()
    assert row.plus_one_count == 1


def test_standing_chop_line_round_trips_through_the_summary_grammar() -> None:
    from sase.chops.sdk import emit_summary, parse_summary

    line = emit_summary(
        "agent_publication",
        {
            "projects": 1,
            "hood_drained": 0,
            "link_drained": 0,
            "referenced_by_drained": 0,
            "active_remaining": 1,
            "parked": 0,
            "lock_busy": 0,
            "deferred_projects": 0,
            "errors": 1,
            "standing": 2,
        },
        reason="proj:opened:drain_error:attempt1,*publisher*:opened:heartbeat_write:attempt1",
    )
    parsed = parse_summary(line)
    assert parsed is not None
    assert parsed.counters["standing"] == 2
    assert parsed.counters["errors"] == 1
    assert (
        parsed.reason
        == "proj:opened:drain_error:attempt1,*publisher*:opened:heartbeat_write:attempt1"
    )


def test_row_scoped_failures_take_no_backoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    freeze_clock(monkeypatch)
    item = publication_item("alice.athena.worker", "a" * 40, created_at=1)
    drains = {"calls": 0}

    def withheld_drain(_key, _selected, **_kwargs):
        drains["calls"] += 1
        return CommitPublicationOutcome(error="withheld row failed")

    run_one_project(monkeypatch, tmp_path, queue_items=(item,), drain=withheld_drain)

    first = publication_job.run_publication_job(work_budget_seconds=10)
    assert first.errors == 0
    alerts = publication_standing.load_standing_alerts()
    [stored] = alerts.values()
    assert stored.failure_kind == "charged_item_error"
    assert not stored.project_scoped
    assert not stored.opened
    assert publication_standing.is_due(alerts, "proj", 1_000_000.0 + 10.0)

    second = publication_job.run_publication_job(work_budget_seconds=10)
    # Pending row-scoped failures keep draining, but are not reported yet.
    assert drains["calls"] == 2
    assert second.errors == 0
    assert second.standing_report == []
    [stored_after_second] = publication_standing.load_standing_alerts().values()
    assert stored_after_second.attempts == 2
    assert not stored_after_second.opened

    third = publication_job.run_publication_job(work_budget_seconds=10)
    assert drains["calls"] == 3
    assert third.errors == 0
    assert third.standing == 1
    assert third.standing_report == ["proj:opened:charged_item_error:attempt3"]

    # Open row-scoped alerts still never back off the next drain.
    fourth = publication_job.run_publication_job(work_budget_seconds=10)
    assert drains["calls"] == 4
    assert fourth.errors == 0
    assert fourth.standing == 1
