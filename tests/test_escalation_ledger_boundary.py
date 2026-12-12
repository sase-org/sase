"""Active-boundary listing and cancel for the escalation incident ledger."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from typing import Any

import pytest

from sase.agent.escalation_ledger import (
    EpisodeAlreadyReserved,
    apply_incident_event,
    cancel_incident,
    list_incidents,
    list_active_boundary_incidents,
)


def test_list_active_boundary_incidents_keeps_live_question_and_plan(
    monkeypatch: Any,
) -> None:
    incidents = [
        {"incident_id": "q", "state": "reserved", "trigger": "question"},
        {"incident_id": "p", "state": "launched", "trigger": "tale_plan"},
        {"incident_id": "e", "state": "launched", "trigger": "epic_plan"},
        {"incident_id": "done", "state": "resolved", "trigger": "question"},
        {"incident_id": "open", "state": "fail_open", "trigger": "question"},
        {"incident_id": "stranded", "state": "reserved", "trigger": "stranded"},
        "skip",
    ]
    monkeypatch.setattr(
        "sase.agent.escalation_ledger.file_lock", lambda _path: nullcontext()
    )
    monkeypatch.setattr(
        "sase.agent.escalation_ledger._read_ledger_unlocked",
        lambda: {"incidents": incidents},
    )
    active = list_active_boundary_incidents()
    assert [item["incident_id"] for item in active] == ["q", "p", "e"]


def test_list_active_boundary_incidents_fail_open_on_ledger_errors(
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(
        "sase.agent.escalation_ledger.file_lock",
        lambda _path: (_ for _ in ()).throw(OSError("locked")),
    )
    assert list_active_boundary_incidents() == []


def test_cancel_incident_applies_cancel_when_live(monkeypatch: Any) -> None:
    events: list[Any] = []
    live = {"incident_id": "inc-1", "state": "launched"}
    monkeypatch.setattr(
        "sase.agent.escalation_ledger.incident_by_id", lambda _iid: dict(live)
    )
    monkeypatch.setattr(
        "sase.agent.escalation_ledger.apply_incident_event",
        lambda event, current=None: (
            events.append((event, current))
            or {"incident": {**live, "state": "cancelled"}}
        ),
    )
    monkeypatch.setattr(
        "sase.agent.escalation_ledger.stamp_event",
        lambda event: {**event, "at": "now"},
    )
    result = cancel_incident("inc-1", "ask now")
    assert result is not None
    event, current = events[0]
    assert event["event"] == "cancel"
    assert event["reason"] == "ask now"
    assert current["state"] == "launched"


def test_cancel_incident_returns_terminal_without_rewriting(monkeypatch: Any) -> None:
    terminal = {"incident_id": "inc-1", "state": "cancelled"}
    monkeypatch.setattr(
        "sase.agent.escalation_ledger.incident_by_id", lambda _iid: dict(terminal)
    )

    def _boom(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("terminal incidents must not be rewritten")

    monkeypatch.setattr("sase.agent.escalation_ledger.apply_incident_event", _boom)
    assert cancel_incident("inc-1", "ask now") == terminal


def test_replayed_launch_is_recorded_as_duplicate_prevention(monkeypatch: Any) -> None:
    ledger: dict[str, Any] = {"incidents": [], "duplicate_launch_replays": []}
    monkeypatch.setattr(
        "sase.agent.escalation_ledger.file_lock", lambda _path: nullcontext()
    )
    monkeypatch.setattr(
        "sase.agent.escalation_ledger._read_ledger_unlocked", lambda: ledger
    )
    monkeypatch.setattr(
        "sase.agent.escalation_ledger._write_ledger_unlocked",
        lambda value: ledger.update(value),
    )
    monkeypatch.setattr(
        "sase.agent.escalation_ledger.escalation_incident_wire_schema_version",
        lambda: 1,
    )
    monkeypatch.setattr(
        "sase.agent.escalation_ledger.apply_escalation_incident_transition",
        lambda _request: {
            "incident": {
                "incident_id": "inc-1",
                "trigger": "question",
                "state": "launched",
            },
            "replayed": True,
        },
    )

    apply_incident_event(
        {
            "event": "launch",
            "incident_id": "inc-1",
            "at": "2026-12-12T12:00:00Z",
        }
    )

    assert ledger["duplicate_launch_replays"] == [
        {
            "incident_id": "inc-1",
            "trigger": "question",
            "at": "2026-12-12T12:00:00Z",
        }
    ]


def test_reservation_rechecks_session_episode_under_ledger_lock(
    tmp_path: Any, monkeypatch: Any
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "sase-home"))
    episode_key = {"kind": "session_boundary", "session_id": "session-1"}

    def reserve(incident_id: str, trigger: str) -> dict[str, Any]:
        return apply_incident_event(
            {
                "event": "reserve",
                "incident_id": incident_id,
                "trigger": trigger,
                "episode_key": episode_key,
                "from_rung": "@medium",
                "to_rung": "@xlarge",
                "concrete": "claude/opus@xhigh",
                "policy_digest": "v1",
                "staged_identity": f"staged:{incident_id}",
            }
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(reserve, "question-1", "question"),
            pool.submit(reserve, "plan-1", "tale_plan"),
        ]
    successes = 0
    blocked = 0
    for future in futures:
        try:
            future.result()
        except EpisodeAlreadyReserved:
            blocked += 1
        else:
            successes += 1

    assert (successes, blocked) == (1, 1)
    incidents = list_incidents()
    assert len(incidents) == 1
    assert incidents[0]["episode_key"] == episode_key


def test_concurrent_modal_and_chop_strand_reservations_claim_one_episode(
    tmp_path: Any, monkeypatch: Any
) -> None:
    from sase.agent.strand_escalation_launch import reserve_strand_escalation_incident

    monkeypatch.setenv("SASE_HOME", str(tmp_path / "sase-home"))
    episode_key = {
        "kind": "strand",
        "project": "demo",
        "bead_id": "sase-demo.1",
        "stranded_since": 1_800_000_000.0,
    }

    def reserve() -> dict[str, Any]:
        return reserve_strand_escalation_incident(
            "demo",
            bead_id="sase-demo.1",
            stranded_since=1_800_000_000.0,
            last_turn="agent-a",
            last_turn_artifact_dir="/tmp/agent-a",
            cause="kept",
            episode_key=episode_key,
            decision={
                "from_rung": "@medium",
                "to_rung": "@xlarge",
                "concrete": "claude/opus@xhigh",
                "policy_digest": "v1",
            },
            predecessor="agent-a",
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(reserve), pool.submit(reserve)]
    successes = 0
    blocked = 0
    for future in futures:
        try:
            future.result()
        except EpisodeAlreadyReserved:
            blocked += 1
        else:
            successes += 1

    assert (successes, blocked) == (1, 1)
    incidents = list_incidents()
    assert len(incidents) == 1
    assert incidents[0]["trigger"] == "strand"
    assert incidents[0]["episode_key"] == episode_key
