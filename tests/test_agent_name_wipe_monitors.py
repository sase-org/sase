"""Forced reuse waits for monitor settlement and for the final writer to exit."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from sase.agent.names import _wipe_execute, _wipe_monitors
from sase.agent.names._wipe_plan import WipePlan
from sase.core.agent_scan_facade import (
    rebuild_agent_artifact_index,
    query_agent_artifact_index,
)
from sase.core.paths import sase_projects_dir
from sase.monitor.store import read_monitor_marker, stop_monitor
from sase.procs.store import get_proc
from sase.procs.submission import reconcile_named_procs

from tests.monitor._fixtures import DEAD_PID, make_starter_agent, write_project_file
from tests.monitor._ghost_fixtures import MONITOR_ID, seed_monitor
from tests.monitor._retention_fixtures import init_retention_repo


@pytest.fixture(autouse=True)
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.delenv("SASE_AGENT_NAME", raising=False)
    monkeypatch.setattr(
        _wipe_execute,
        "request_user_kill",
        Mock(side_effect=AssertionError("raw monitor kill")),
    )
    monkeypatch.setattr(_wipe_monitors, "_WAIT_SECONDS", 0.1)


def _plan(path: Path) -> WipePlan:
    return WipePlan("acme--mon", artifact_dirs={path}, names={"acme--mon"})


def _update(path: Path, **fields: Any) -> None:
    meta = path / "agent_meta.json"
    meta.write_text(json.dumps({**json.loads(meta.read_text()), **fields}))


@pytest.mark.parametrize(
    ("initial", "expected"),
    [
        ("running", "killed"),
        ("pending", "killed"),
        ("success", "success"),
        ("killed", "killed"),
    ],
)
@pytest.mark.parametrize("markers", ["absent", "done"])
def test_stop_every_named_owner(
    tmp_path: Path, initial: str, expected: str, markers: str
) -> None:
    path = seed_monitor(tmp_path, status=initial)
    if markers == "absent":
        (path / "agent_meta.json").unlink()
    else:
        _update(path, monitor_settled=True, monitor_state="completed")
        (path / "done.json").write_text(
            json.dumps({"monitor_id": MONITOR_ID, "monitor_state": "completed"})
        )
    result = _wipe_execute.execute_wipe_plan(_plan(path))
    assert not result.errors
    assert result.killed_processes == 0
    assert not path.exists()
    proc = get_proc(MONITOR_ID)
    assert proc and proc.status == expected
    if initial in {"running", "pending"}:
        assert proc.stop_requested_by == "force_reuse_cleanup"
    else:
        assert not proc.stop_requested_at
    reconcile_named_procs()
    assert not path.exists()


@pytest.mark.parametrize(
    "mode",
    [
        "staged",
        "held",
        "wrong_id",
        "wrong_origin",
        "wrong_request",
        "retained",
        "blocked",
        "changed",
        "successor",
        "lost_row",
    ],
)
def test_unverified_stop_blocks_the_entire_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    path = seed_monitor(
        tmp_path, origin="other" if mode == "wrong_origin" else "monitor"
    )
    if mode == "staged":
        _update(path, monitor_state="staged")
    elif mode == "held":
        _update(path, monitor_stage_held=True)
    elif mode == "wrong_id":
        _update(path, monitor_id="other")
    elif mode == "wrong_request":
        from sase.procs.runtime import proc_request_sidecar_path

        proc_request_sidecar_path(MONITOR_ID).write_text(
            json.dumps({"artifacts_dir": str(tmp_path / "other")})
        )
    elif mode == "retained":
        from sase.monitor.claims import MONITOR_WORKSPACE_CLAIM_WORKFLOW

        reconcile_named_procs()
        pinned = SimpleNamespace(
            pinned=True,
            workflow=MONITOR_WORKSPACE_CLAIM_WORKFLOW,
            pid=DEAD_PID,
            artifacts_timestamp=path.name,
        )
        monkeypatch.setattr(
            "sase.running_field.get_claimed_workspaces", lambda *_: [pinned]
        )
    elif mode == "successor":
        _update(
            path,
            monitor_followup_outcome="launched",
            monitor_followup_agent="acme--next",
        )
    elif mode == "blocked":
        reconcile_named_procs()
        monkeypatch.setattr("sase.procs.identity.supervisor_is_alive", lambda *a: True)
    elif mode in {"changed", "lost_row"}:
        real = _wipe_monitors.verify_monitors

        def change(*args: Any) -> None:
            if mode == "changed":
                _update(path, monitor_id="replacement")
            else:
                monkeypatch.setattr("sase.procs.store.get_proc", lambda *a, **kw: None)
            real(*args)

        monkeypatch.setattr(_wipe_monitors, "verify_monitors", change)
    ordinary = tmp_path / "ordinary"
    ordinary.mkdir()
    (ordinary / "done.json").write_text("{}")
    bundle = tmp_path / "bundle.json"
    bundle.write_text("{}")
    plan = _plan(path)
    plan.artifact_dirs.add(ordinary)
    plan.bundle_paths.add(bundle)
    for name in (
        "_release_artifact_workspace",
        "delete_agent_artifact_index_artifacts",
        "delete_registered_name",
    ):
        monkeypatch.setattr(_wipe_execute, name, Mock(side_effect=AssertionError(name)))
    result = _wipe_execute.execute_wipe_plan(plan)
    assert result.errors and result.killed_processes == 0
    assert path.exists() and ordinary.exists() and bundle.exists()
    assert not result.artifact_dirs_removed
    assert all(
        not getattr(_wipe_execute, name).called
        for name in (
            "_release_artifact_workspace",
            "delete_agent_artifact_index_artifacts",
            "delete_registered_name",
        )
    )


@pytest.mark.parametrize("dirty", [True, False])
def test_terminal_monitor_with_remaining_workspace_claim(
    tmp_path: Path, dirty: bool
) -> None:
    from sase.running_field import WorkspaceClaim, get_claimed_workspaces

    path = seed_monitor(tmp_path)
    reconcile_named_procs()
    checkout = init_retention_repo(tmp_path / "repo", dirty=dirty)
    _update(path, workspace_num=3, workspace_dir=str(checkout))
    project = write_project_file(
        "proj",
        running_claims=[
            WorkspaceClaim(
                3, "ace-monitor", "acme", pid=DEAD_PID, artifacts_timestamp=path.name
            )
        ],
    )
    ordinary = tmp_path / "ordinary"
    ordinary.mkdir()
    running = ordinary / "running.json"
    running.write_text("{}")
    plan = _plan(path)
    plan.artifact_dirs.add(ordinary)
    result = _wipe_execute.execute_wipe_plan(plan)
    claims = get_claimed_workspaces(project)
    if dirty:
        assert len(claims) == 1 and claims[0].pinned
        assert result.errors and not result.artifact_dirs_removed
        assert path.exists() and running.exists()
    else:
        assert not claims and not result.errors
        assert not path.exists() and not ordinary.exists()


def test_named_stop_without_reported_pid(tmp_path: Path) -> None:
    path = seed_monitor(tmp_path, status="running", pid=None)
    result = _wipe_execute.execute_wipe_plan(_plan(path))
    assert not result.errors and result.killed_processes == 0
    proc = get_proc(MONITOR_ID)
    assert (
        proc
        and proc.status == "killed"
        and proc.stop_requested_by == "force_reuse_cleanup"
    )
    assert not path.exists()


def test_recycled_supervisor_pid_is_not_signalled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = seed_monitor(tmp_path, status="running", pid=os.getpid())
    monkeypatch.setattr(
        "sase.procs.identity.process_identity_matches", lambda *_: False
    )
    signal = Mock(return_value=None)
    monkeypatch.setattr(os, "kill", signal)
    result = _wipe_execute.execute_wipe_plan(_plan(path))
    assert not result.errors and result.killed_processes == 0
    assert all(call.args[1] == 0 for call in signal.call_args_list)


def test_legacy_monitor_requires_confirmed_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = Path(
        make_starter_agent(
            "proj",
            "20260906120000",
            "acme--mon",
            agent_session="acme",
            agent_session_role="monitor",
            monitor_id=MONITOR_ID,
            monitor_state="running",
            pid=DEAD_PID,
            monitor_command="true",
            monitor_cwd=str(tmp_path),
        )
    )
    record = read_monitor_marker("proj", str(path))
    assert record
    stuck = Mock(return_value=record)
    monkeypatch.setattr("sase.monitor.store.stop_monitor", stuck)
    assert _wipe_execute.execute_wipe_plan(_plan(path)).errors
    stuck.assert_called_once_with(record, wait_for_supervisor_exit=True)
    assert path.exists()
    _update(path, monitor_state="stopped", monitor_settled=True)
    (path / "done.json").write_text(
        json.dumps({"monitor_state": "stopped", "monitor_id": MONITOR_ID})
    )
    assert not _wipe_execute.execute_wipe_plan(_plan(path)).errors


@pytest.mark.parametrize("worker", [False, True])
def test_projected_running_stop_resumes_dead_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, worker: bool
) -> None:
    path = seed_monitor(tmp_path)
    record = read_monitor_marker("proj", str(path))
    assert record and record.monitor_state == "running"
    if worker:
        from sase.monitor.cleanup import execute_monitor_stop_intents

        monkeypatch.setattr("sase.monitor.store.list_monitors", lambda: [record])
        effects = SimpleNamespace(
            monitor_stop_requests=[SimpleNamespace(monitor_id=MONITOR_ID)]
        )
        execute_monitor_stop_intents(SimpleNamespace(side_effects=effects))
        stopped = read_monitor_marker("proj", str(path))
    else:
        stopped = stop_monitor(record)
    assert stopped
    proc = get_proc(MONITOR_ID)
    assert proc and proc.status == "success" and proc.exit_code == 0
    assert stopped.monitor_state == "completed"


def test_real_monitor_wipe_stays_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.monitor.test_monitor_proc_facade import _start

    record = _start(
        tmp_path, monkeypatch, command="sleep 30", next_action="Never launch this"
    )
    path = Path(record.artifacts_dir)
    try:
        result = _wipe_execute.execute_wipe_plan(_plan(path))
        assert not result.errors
        assert result.killed_processes == 1
        proc = get_proc(record.monitor_id)
        assert (
            proc
            and proc.status == "killed"
            and proc.stop_requested_by == "force_reuse_cleanup"
        )
        reconcile_named_procs()
        index = tmp_path / "index.sqlite"
        rebuild_agent_artifact_index(index, sase_projects_dir())
        rows = query_agent_artifact_index(index, sase_projects_dir()).records
        assert all(row.artifact_dir != str(path) for row in rows)
        assert not path.exists()
    finally:
        if path.exists():
            stop_monitor(record, wait_for_supervisor_exit=True)
