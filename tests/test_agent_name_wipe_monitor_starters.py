"""Starter dirs with copied monitor markers wipe through the normal path."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from sase.agent.names import _wipe_execute, _wipe_monitors
from sase.agent.names._wipe_plan import WipePlan
from sase.procs.store import get_proc

from tests.monitor._fixtures import DEAD_PID, make_starter_agent
from tests.monitor._ghost_fixtures import MONITOR_ID, TIMESTAMP, seed_monitor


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


def _starter(
    timestamp: str,
    **meta_overrides: Any,
) -> Path:
    base: dict[str, Any] = {
        "agent_session": "acme",
        "pid": DEAD_PID,
        "monitor_id": MONITOR_ID,
    }
    base.update(meta_overrides)
    path = Path(make_starter_agent("proj", timestamp, "acme--plan", **base))
    (path / "done.json").write_text(
        json.dumps({"name": "acme--plan", "outcome": "completed"})
    )
    return path


STARTER_VARIANTS: tuple[dict[str, Any], ...] = (
    {"agent_session_role": "root", "role_suffix": "--plan"},
    {"role_suffix": "--plan"},
    {"monitor_member_agent_name": "acme--mon"},
)


@pytest.mark.parametrize("status", ["success", "running"])
@pytest.mark.parametrize("starter_meta", STARTER_VARIANTS)
def test_starter_and_member_wipe_together(
    tmp_path: Path, status: str, starter_meta: dict[str, Any]
) -> None:
    member = seed_monitor(tmp_path, status=status)
    starter = _starter("20260906120100", **starter_meta)
    plan = WipePlan(
        "acme",
        artifact_dirs={member, starter},
        names={"acme--mon", "acme--plan"},
    )
    assert set(_wipe_monitors.discover_monitors(plan)) == {member}
    result = _wipe_execute.execute_wipe_plan(plan)
    assert not result.errors
    assert not member.exists() and not starter.exists()
    proc = get_proc(MONITOR_ID)
    assert proc is not None
    if status == "running":
        assert proc.status == "killed"
        assert proc.stop_requested_by == "force_reuse_cleanup"


def test_starter_workspace_released_member_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = seed_monitor(tmp_path, status="success")
    starter = _starter(
        "20260906120100",
        agent_session_role="root",
        role_suffix="--plan",
    )
    plan = WipePlan(
        "acme",
        artifact_dirs={member, starter},
        names={"acme--mon", "acme--plan"},
    )
    real = _wipe_execute._release_artifact_workspace
    spy = Mock(wraps=real)
    monkeypatch.setattr(_wipe_execute, "_release_artifact_workspace", spy)
    assert not _wipe_execute.execute_wipe_plan(plan).errors
    released = {call.args[0] for call in spy.call_args_list}
    assert starter in released
    assert member not in released


def test_starter_only_wipe_leaves_member_running(tmp_path: Path) -> None:
    member = seed_monitor(tmp_path, status="running")
    starter = _starter(
        "20260906120100",
        agent_session_role="root",
        role_suffix="--plan",
    )
    plan = WipePlan("acme--plan", artifact_dirs={starter}, names={"acme--plan"})
    assert _wipe_monitors.discover_monitors(plan) == {}
    assert not _wipe_execute.execute_wipe_plan(plan).errors
    assert not starter.exists()
    assert member.exists()
    proc = get_proc(MONITOR_ID)
    assert proc is not None and proc.status == "running"
    assert not proc.stop_requested_at


def test_unprovable_legacy_owner_still_fails_closed(tmp_path: Path) -> None:
    member = seed_monitor(tmp_path, status="success")
    assert TIMESTAMP == "20260906120000"
    legacy = Path(
        make_starter_agent(
            "proj",
            "20260906120200",
            "acme",
            pid=DEAD_PID,
            monitor_id=MONITOR_ID,
        )
    )
    plan = WipePlan("acme", artifact_dirs={member, legacy}, names={"acme"})
    result = _wipe_execute.execute_wipe_plan(plan)
    assert result.errors
    assert "cannot verify monitor proc" in "; ".join(result.errors)
    assert member.exists() and legacy.exists()


def test_shared_batch_failure_collapses_to_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.names import _forced_reuse
    from sase.agent.names._forced_reuse import ForcedReuseCleanupBatchError

    shared = "forced reuse cleanup failed: boom"
    results = (
        SimpleNamespace(
            target_name="acme--plan",
            found=True,
            errors=(shared,),
            skipped_container_kind=None,
            registry_names_removed=(),
        ),
        SimpleNamespace(
            target_name="acme--code",
            found=True,
            errors=(shared,),
            skipped_container_kind=None,
            registry_names_removed=(),
        ),
    )
    monkeypatch.setattr(
        _forced_reuse, "_wipe_names_for_reuse_batch", lambda *a, **k: results
    )
    with pytest.raises(ForcedReuseCleanupBatchError) as excinfo:
        _forced_reuse.wipe_force_reuse_owners(
            ("acme--plan", "acme--code"), allow_container_skip=False
        )
    message = str(excinfo.value)
    assert message.count(shared) == 1
    assert "'acme--plan'" in message and "'acme--code'" in message
    assert set(excinfo.value.remaining_names) == {"acme--plan", "acme--code"}
