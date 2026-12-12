"""Synthetic incident-ledger coverage for the escalation outcomes report."""

from __future__ import annotations

from datetime import datetime, timezone, UTC

from sase.agents.cli_escalation import _build_escalation_report


def test_report_groups_outcomes_and_replay_prevention_by_trigger() -> None:
    report = _build_escalation_report(
        [
            {
                "incident_id": "q1",
                "trigger": "question",
                "state": "forwarded",
                "category": "authority",
                "provider_switched": True,
                "created_at": "2026-12-01T00:00:00Z",
                "updated_at": "2026-12-01T00:02:00Z",
            },
            {
                "incident_id": "q2",
                "trigger": "question",
                "state": "fail_open",
                "reason": "no floor candidate",
                "created_at": "2026-12-02T00:00:00Z",
                "updated_at": "2026-12-02T00:00:00Z",
            },
            {
                "incident_id": "p1",
                "trigger": "epic_plan",
                "state": "resolved",
                "created_at": "2026-12-03T00:00:00Z",
                "updated_at": "2026-12-03T00:10:00Z",
            },
            {
                "incident_id": "old",
                "trigger": "question",
                "state": "failed",
                "created_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:01:00Z",
            },
        ],
        [
            {"trigger": "question", "at": "2026-12-04T00:00:00Z"},
            {"trigger": "question", "at": "2026-12-05T00:00:00Z"},
            {"trigger": "epic_plan", "at": "2026-12-06T00:00:00Z"},
        ],
        since=datetime(2026, 11, 30, tzinfo=UTC),
        since_label="30d",
    )

    questions = report["triggers"]["question"]
    assert questions["eligible_incidents"] == 2
    assert questions["escalated"] == 1
    assert questions["fail_open_by_reason"] == {"no floor candidate": 1}
    assert questions["forwarded_by_category"] == {"authority": 1}
    assert questions["provider_switches"] == 1
    assert questions["duplicate_launches_prevented"] == 2
    assert questions["median_seconds_to_useful_human_notification"] == 60

    plans = report["triggers"]["epic_plan"]
    assert plans["resolved"] == 1
    assert plans["duplicate_launches_prevented"] == 1


def test_report_empty_ledger_has_stable_zero_shape() -> None:
    report = _build_escalation_report(
        [],
        [],
        since=datetime(2026, 12, 1, tzinfo=UTC),
        since_label="30d",
    )
    assert report["schema_version"] == 1
    assert report["triggers"] == {}
    assert report["totals"]["eligible_incidents"] == 0
    assert report["totals"]["median_seconds_to_useful_human_notification"] is None
