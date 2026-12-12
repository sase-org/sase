"""Escalation chop reconciliation of launched successors and the incident sweep."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import sase.scripts._escalation_chop_reconcile as reconcile_mod
import sase.scripts._escalation_chop_transitions as transitions_mod
from sase.agent.escalation_publish import PublishedBoundary
from sase.scripts._escalation_chop_common import Counts
from tests._axe_chop_escalation_helpers import patch_member_facts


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
    patch_member_facts(monkeypatch)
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
    patch_member_facts(monkeypatch)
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
