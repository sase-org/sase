"""Standing sidecar connect and role-streak notification tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from sase._sidecar_alerts import (
    SIDECAR_ALERT_SENDER,
    dirty_porcelain_paths,
    reconcile_sidecar_alerts,
)
from sase._sidecar_auto_sync_schedule import (
    ROLE_STREAK_SECONDS,
    ScheduleEntry,
    connect_schedule_key,
)
from sase.notifications.store import load_notifications
from tests._conftest_environment import redirect_sase_home


def _now() -> datetime:
    return datetime(2026, 11, 29, 12, tzinfo=UTC)


def _connect_entry(**overrides: object) -> ScheduleEntry:
    now = _now()
    values: dict[str, object] = {
        "failures": 1,
        "next_attempt_at": now,
        "last_reason": "repo_missing",
        "last_error": "GitHub sidecar repository acme/widget--plans does not exist",
        "missing_repos": ("acme/widget--plans",),
        "missing_roles": ("plans",),
        "first_failed_at": now,
        "project_root": "/tmp/widget",
    }
    values.update(overrides)
    return ScheduleEntry(**values)  # type: ignore[arg-type]


def _role_entry(**overrides: object) -> ScheduleEntry:
    now = _now()
    values: dict[str, object] = {
        "failures": 3,
        "next_attempt_at": now,
        "last_reason": "dirty",
        "last_status": "dirty",
        "last_error": "sidecar clone has local changes",
        "clone_dir": "/tmp/widget/sase/repos/plans",
        "dirty_paths": ("notes.md", "sase.yml"),
        "first_failed_at": now - timedelta(seconds=ROLE_STREAK_SECONDS),
        "project_root": "/tmp/widget",
    }
    values.update(overrides)
    return ScheduleEntry(**values)  # type: ignore[arg-type]


def _rows(*, include_dismissed: bool = False):
    return [
        row
        for row in load_notifications(include_dismissed=include_dismissed)
        if row.sender == SIDECAR_ALERT_SENDER
    ]


def test_connect_row_opens_once_and_does_not_plus_one_unchanged_repeats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    state = {connect_schedule_key("widget"): _connect_entry()}

    assert reconcile_sidecar_alerts(state, now=_now()) is True
    first = _rows()
    assert len(first) == 1
    assert first[0].plus_one_count == 0
    assert "sase repo init" in " ".join(first[0].notes)
    assert "sase project disable widget" in " ".join(first[0].notes)
    assert first[0].dedup_key == "sidecar-connect:widget:repo_missing"

    assert reconcile_sidecar_alerts(state, now=_now()) is False
    second = _rows()
    assert len(second) == 1
    assert second[0].id == first[0].id
    assert second[0].plus_one_count == 0


def test_connect_row_plus_ones_when_missing_set_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    state = {connect_schedule_key("widget"): _connect_entry()}
    reconcile_sidecar_alerts(state, now=_now())

    state[connect_schedule_key("widget")] = _connect_entry(
        missing_repos=("acme/widget--plans", "acme/widget--beads"),
        missing_roles=("plans", "beads"),
        announced_missing_repos=("acme/widget--plans",),
    )
    assert reconcile_sidecar_alerts(state, now=_now() + timedelta(minutes=1)) is True
    rows = _rows()
    assert len(rows) == 1
    assert rows[0].plus_one_count == 1


def test_connect_row_dismisses_on_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    state = {connect_schedule_key("widget"): _connect_entry()}
    reconcile_sidecar_alerts(state, now=_now())
    assert _rows()[0].dismissed is False

    assert reconcile_sidecar_alerts({}, now=_now()) is False
    rows = _rows(include_dismissed=True)
    assert len(rows) == 1
    assert rows[0].dismissed is True


def test_role_streak_opens_at_six_hours_lists_dirty_paths_and_dismisses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    too_soon = _role_entry(first_failed_at=_now() - timedelta(hours=5))
    state = {"widget:plans": too_soon}
    assert reconcile_sidecar_alerts(state, now=_now()) is False
    assert _rows() == []

    due = _role_entry()
    state = {"widget:plans": due}
    assert reconcile_sidecar_alerts(state, now=_now()) is True
    rows = _rows()
    assert len(rows) == 1
    notes = " ".join(rows[0].notes)
    assert "dirty" in notes
    assert "notes.md" in notes
    assert "sase.yml" in notes
    assert rows[0].dedup_key == "sidecar-sync:widget:plans"
    assert rows[0].plus_one_count == 0

    assert reconcile_sidecar_alerts(state, now=_now()) is False
    assert _rows()[0].plus_one_count == 0

    assert reconcile_sidecar_alerts({}, now=_now()) is False
    dismissed = _rows(include_dismissed=True)
    assert dismissed[0].dismissed is True


def test_dirty_porcelain_paths_are_read_only(tmp_path: Path) -> None:
    repo = tmp_path / "clone"
    repo.mkdir()
    (repo / "tracked.txt").write_text("ok\n", encoding="utf-8")
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "tracked.txt"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"],
        cwd=repo,
        check=True,
    )
    (repo / "dirty.txt").write_text("new\n", encoding="utf-8")
    (repo / "tracked.txt").write_text("changed\n", encoding="utf-8")

    paths = dirty_porcelain_paths(str(repo), limit=10)
    assert "dirty.txt" in paths
    assert "tracked.txt" in paths
    status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "dirty.txt" in status.stdout
