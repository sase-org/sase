"""Source-reader coverage for the Artifacts Beads pane: triage gates and board reads."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.ace.tui.widgets.artifacts import beads_data_sources
from sase.bead.model import Issue, IssueType
from sase.core import bead_read_facade
from sase.notifications.models import Notification


def test_triage_gate_matches_request_payload_not_request_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "request_id": "opaque-random-id",
                "created_at": "2026-08-01T10:00:00-04:00",
                "payload": {"project": "alpha", "bead_id": "alpha-task"},
            }
        ),
        encoding="utf-8",
    )
    notification = Notification(
        id="notification-1",
        timestamp="2026-08-01T10:01:00-04:00",
        sender="bead",
        action="TaskTriage",
        action_data={"request_id": "does-not-contain-the-bead-id"},
    )
    monkeypatch.setattr(
        "sase.notifications.store.load_notifications",
        lambda **_kwargs: [notification],
    )
    monkeypatch.setattr(
        "sase.notification_gates.paths.resolve_notification_bundle",
        lambda _notification: SimpleNamespace(request=request),
    )

    matches = beads_data_sources.load_pending_triage()

    gate = matches[("alpha", "alpha-task")]
    assert gate.notification_id == notification.id
    assert gate.request_id == "opaque-random-id"
    assert gate.created_at == "2026-08-01T10:00:00-04:00"


def test_load_project_beads_serves_board_from_one_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The board snapshot lane must not call list/ready/blocked (sase-1h8.6)."""
    task = Issue("alpha-task", "Task", issue_type=IssueType.TASK)
    snapshot = bead_read_facade._BeadBoardSnapshot(
        issues=[task],
        ready_ids=frozenset({task.id}),
        blocked_ids=frozenset(),
    )

    def fail(_path: Path) -> object:
        raise AssertionError("board lane must not use the three-read fallback")

    monkeypatch.setattr(bead_read_facade, "board_snapshot", lambda _path: snapshot)
    monkeypatch.setattr(bead_read_facade, "list_issues", fail)
    monkeypatch.setattr(bead_read_facade, "ready", fail)
    monkeypatch.setattr(bead_read_facade, "blocked", fail)

    issues, ready_ids, blocked_ids = beads_data_sources.load_project_beads(
        tmp_path / "beads"
    )

    assert issues == [task]
    assert ready_ids == frozenset({task.id})
    assert blocked_ids == frozenset()


def test_load_project_beads_falls_back_without_board_binding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = Issue("alpha-task", "Task", issue_type=IssueType.TASK)
    calls: list[str] = []

    def record(name: str, result: object) -> object:
        def load(_path: Path) -> object:
            calls.append(name)
            return result

        return load

    monkeypatch.setattr(bead_read_facade, "board_snapshot", lambda _path: None)
    monkeypatch.setattr(bead_read_facade, "list_issues", record("list", [task]))
    monkeypatch.setattr(bead_read_facade, "ready", record("ready", [task]))
    monkeypatch.setattr(bead_read_facade, "blocked", record("blocked", []))

    issues, ready_ids, blocked_ids = beads_data_sources.load_project_beads(
        tmp_path / "beads"
    )

    assert issues == [task]
    assert ready_ids == frozenset({task.id})
    assert blocked_ids == frozenset()
    assert calls == ["list", "ready", "blocked"]
