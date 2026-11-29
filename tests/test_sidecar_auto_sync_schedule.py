"""Schedule JSON round-trip for sidecar auto-sync backoff state."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from sase._sidecar_auto_sync_schedule import (
    ScheduleEntry,
    connect_entry_for,
    connect_schedule_key,
    read_schedule_state,
    write_schedule_state,
)


def test_legacy_entries_load_without_new_fields(tmp_path: Path) -> None:
    path = tmp_path / "sidecar_auto_sync_schedule.json"
    path.write_text(
        """{
  "proj:__connect__": {
    "failures": 3,
    "next_attempt_at": "2026-11-29T12:00:00+00:00"
  }
}
""",
        encoding="utf-8",
    )

    state = read_schedule_state(path)
    entry = state[connect_schedule_key("proj")]
    assert entry.failures == 3
    assert entry.last_reason is None
    assert entry.missing_repos == ()
    assert entry.first_failed_at is None
    assert entry.announced_missing_repos is None


def test_new_fields_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "sidecar_auto_sync_schedule.json"
    now = datetime(2026, 11, 29, 12, tzinfo=UTC)
    original = ScheduleEntry(
        failures=4,
        next_attempt_at=now,
        last_reason="repo_missing",
        last_error="GitHub sidecar repository acme/widget--plans does not exist",
        missing_repos=("acme/widget--plans", "acme/widget--beads"),
        missing_roles=("plans", "beads"),
        first_failed_at=now,
        project_root="/tmp/widget",
        announced_missing_repos=("acme/widget--plans",),
    )
    write_schedule_state(path, {connect_schedule_key("widget"): original})

    loaded = read_schedule_state(path)[connect_schedule_key("widget")]
    assert loaded.last_reason == "repo_missing"
    assert loaded.missing_repos == ("acme/widget--plans", "acme/widget--beads")
    assert loaded.missing_roles == ("plans", "beads")
    assert loaded.project_root == "/tmp/widget"
    assert loaded.announced_missing_repos == ("acme/widget--plans",)
    assert loaded.repo_for_role("beads") == "acme/widget--beads"
    assert connect_entry_for("widget", path=path) == loaded


def test_role_skip_fields_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "sidecar_auto_sync_schedule.json"
    now = datetime(2026, 11, 29, 12, tzinfo=UTC)
    original = ScheduleEntry(
        failures=8,
        next_attempt_at=now,
        last_reason="dirty",
        last_status="dirty",
        last_error="sidecar clone has local changes",
        clone_dir="/tmp/widget/sase/repos/plans",
        dirty_paths=("202610/closed.plan-decisions.json",),
        first_failed_at=now,
        announced_status="dirty",
        announced_dirty_paths=("202610/closed.plan-decisions.json",),
    )
    write_schedule_state(path, {"widget:plans": original})

    loaded = read_schedule_state(path)["widget:plans"]
    assert loaded.last_status == "dirty"
    assert loaded.dirty_paths == ("202610/closed.plan-decisions.json",)
    assert loaded.clone_dir == "/tmp/widget/sase/repos/plans"
    assert loaded.announced_status == "dirty"
