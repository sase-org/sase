"""Active-boundary listing and cancel for the escalation incident ledger."""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any

from sase.agent.escalation_ledger import (
    cancel_incident,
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
