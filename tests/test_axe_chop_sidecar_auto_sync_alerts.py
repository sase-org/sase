"""Chop integration for sidecar connect reasons and role-streak alerts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from sase._sidecar_alerts import SIDECAR_ALERT_SENDER
from sase._sidecar_auto_sync import SidecarSyncResult
from sase.notifications.store import load_notifications
from sase.sdd.store import SddSidecarRepoMissingError
import sase.scripts.sase_chop_sidecar_auto_sync as sidecar_sync_chop
from tests._axe_chop_sidecar_auto_sync_support import (
    configure_sidecar_sync,
    enable_connect_leg,
    make_project,
    make_runtime,
)
from tests._conftest_environment import redirect_sase_home
from tests.test_axe_chop_sidecar_auto_sync_connect import _CONNECT_KEY, _read_state


def _freeze_clock(monkeypatch: pytest.MonkeyPatch) -> list[datetime]:
    current_time = [datetime(2026, 11, 29, 12, tzinfo=UTC)]
    monkeypatch.setattr(sidecar_sync_chop, "_utc_now", lambda: current_time[0])
    return current_time


def _alert_rows(*, include_dismissed: bool = False):
    return [
        row
        for row in load_notifications(include_dismissed=include_dismissed)
        if row.sender == SIDECAR_ALERT_SENDER
    ]


def test_connect_failure_persists_typed_repo_missing_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_sidecar_sync(
        monkeypatch,
        tmp_path,
        records=[make_project(tmp_path)],
        roles_by_project={},
    )

    def failing_connect(primary: str, _workspace_num: int) -> bool:
        raise SddSidecarRepoMissingError(
            provider="GitHub",
            repo="acme/proj--plans",
            role="plans",
            project_root=primary,
            missing=(("plans", "acme/proj--plans"),),
        )

    enable_connect_leg(
        monkeypatch, connected_projects=set(), auto_connect=failing_connect
    )
    _freeze_clock(monkeypatch)
    sidecar_sync_chop._run(make_runtime(tmp_path))

    entry = _read_state(tmp_path)[_CONNECT_KEY]
    assert entry["failures"] == 1
    assert entry["last_reason"] == "repo_missing"
    assert entry["missing_repos"] == ["acme/proj--plans"]
    assert entry["missing_roles"] == ["plans"]
    assert "sase repo init" in str(entry["last_error"])


def test_chop_opens_connect_row_and_dismisses_on_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    configure_sidecar_sync(
        monkeypatch,
        tmp_path,
        records=[make_project(tmp_path)],
        roles_by_project={},
        enable_alerts=True,
    )
    connected: set[str] = set()

    def connect(primary: str, _workspace_num: int) -> bool:
        raise SddSidecarRepoMissingError(
            provider="GitHub",
            repo="acme/proj--plans",
            role="plans",
            project_root=primary,
        )

    enable_connect_leg(monkeypatch, connected_projects=connected, auto_connect=connect)
    current_time = _freeze_clock(monkeypatch)
    runtime = make_runtime(tmp_path)

    sidecar_sync_chop._run(runtime)
    rows = _alert_rows()
    assert len(rows) == 1
    assert rows[0].dedup_key == "sidecar-connect:proj:repo_missing"
    assert rows[0].dismissed is False

    connected.add("proj")
    current_time[0] += timedelta(hours=1)
    sidecar_sync_chop._run(runtime)
    dismissed = _alert_rows(include_dismissed=True)
    assert dismissed[0].dismissed is True


def test_chop_opens_role_streak_after_six_hours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    project = make_project(tmp_path)
    clone = Path(project.workspace_dir) / "sase" / "repos" / "plans"
    clone.mkdir(parents=True)
    configure_sidecar_sync(
        monkeypatch,
        tmp_path,
        records=[project],
        roles_by_project={"proj": ("plans",)},
        enable_alerts=True,
    )
    monkeypatch.setattr(
        sidecar_sync_chop,
        "sync_primary_sidecar_role",
        lambda _project, role, **_kw: SidecarSyncResult(
            "proj",
            role,
            "dirty",
            "sidecar clone has local changes",
            str(clone),
        ),
    )
    monkeypatch.setattr(
        sidecar_sync_chop,
        "dirty_porcelain_paths",
        lambda _clone_dir, **_kw: ("orphan.plan-decisions.json",),
    )
    current_time = _freeze_clock(monkeypatch)
    runtime = make_runtime(tmp_path)

    sidecar_sync_chop._run(runtime)
    assert _alert_rows() == []

    current_time[0] += timedelta(hours=6)
    sidecar_sync_chop._run(runtime)
    rows = _alert_rows()
    assert len(rows) == 1
    assert rows[0].dedup_key == "sidecar-sync:proj:plans"
    assert "orphan.plan-decisions.json" in " ".join(rows[0].notes)
    assert "dirty" in " ".join(rows[0].notes)

    monkeypatch.setattr(
        sidecar_sync_chop,
        "sync_primary_sidecar_role",
        lambda _project, role, **_kw: SidecarSyncResult(
            "proj", role, "up_to_date", "already fresh", str(clone)
        ),
    )
    current_time[0] += timedelta(hours=1)
    sidecar_sync_chop._run(runtime)
    assert _alert_rows(include_dismissed=True)[0].dismissed is True
