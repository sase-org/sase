"""Forced reuse can discard a never-launched monitor with its stopped starter."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import threading
from uuid import uuid4

import pytest

from sase.agent.names import _wipe_execute, _wipe_monitors
from sase.agent.names._wipe_plan import WipePlan
from sase.agent.staged_handoff import (
    STAGED_HANDOFF_FILENAME,
    acquire_adoption_lock,
    read_staged_handoff,
)
from sase.axe.run_agent_helpers_artifacts import update_meta_fields
from sase.core.process_identity import process_identity_token
from sase.core.tool_run import tool_run_show
from sase.monitor.staged_owner import clear_staged_owner_index, read_staged_owner_index
from sase.monitor.start_stage import cleanup_staged_monitor, stage_monitor
from sase.monitor.store import read_monitor_marker
from sase.procs.models import ProcReserve
from sase.procs.store import get_proc, reserve_proc
from tests.monitor._fixtures import DEAD_PID
from tests.monitor._ghost_fixtures import NOW
from tests.monitor._start_stage import (
    sandbox_home as sandbox_home,
    sandbox_project,
    stage_env,
    stage_request,
)


@dataclass(frozen=True)
class _Stage:
    starter: Path
    member: Path
    monitor_id: str
    run_id: str

    def plan(self) -> WipePlan:
        return WipePlan(
            "acme",
            artifact_dirs={self.starter, self.member},
            names={"acme--plan", "acme--mon"},
        )

    def assert_blocked(self, plan: WipePlan, reason: str) -> None:
        before = read_staged_handoff(str(self.starter))
        assert before is not None
        meta = self.member / "agent_meta.json"
        original = meta.read_bytes()
        result = _wipe_execute.execute_wipe_plan(plan)
        assert not result.artifact_dirs_removed and not result.killed_processes
        error = " ".join(result.errors)
        assert reason in error
        assert "acme--plan" in error and "acme--mon" in error
        assert read_staged_handoff(str(self.starter)) == before
        assert meta.read_bytes() == original
        assert not (self.member / "done.json").exists()
        assert read_staged_owner_index(self.monitor_id) is not None
        assert tool_run_show(self.run_id)["run"]["state"] == "created"


@pytest.fixture
def stage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Stage:
    root = sandbox_project(tmp_path)
    monkeypatch.setattr(
        "sase.monitor.start_prepare.get_monitor_tool_wrap", lambda: "verify"
    )
    dirs = stage_env(
        tmp_path,
        monkeypatch,
        starter_name="acme--plan",
        cwd=str(root),
        workspace_dir=str(root),
    )
    staged = stage_monitor(stage_request(tmp_path, cwd=str(root), profile="verify"))
    record = staged.record
    dirs.append(record.artifacts_dir)
    update_meta_fields(
        dirs[0],
        {
            "pid": DEAD_PID,
            "agent_session_role": "root",
            "role_suffix": "--plan",
            "monitor_id": record.monitor_id,
        },
    )
    update_meta_fields(record.artifacts_dir, {"monitor_stage_held": True})
    monkeypatch.setattr(
        _wipe_execute, "request_user_kill", lambda *a, **kw: pytest.fail("raw kill")
    )
    monkeypatch.setattr(_wipe_monitors, "_WAIT_SECONDS", 0.1)
    assert record.tool_run_id
    assert record.member_agent_name == "acme--mon"
    assert get_proc(record.monitor_id) is None
    assert read_staged_owner_index(record.monitor_id) is not None
    return _Stage(
        Path(dirs[0]), Path(record.artifacts_dir), record.monitor_id, record.tool_run_id
    )


@pytest.mark.parametrize(
    "mode", ["held", "staged", "already_settled", "missing_starter", "missing_handoff"]
)
def test_discard_unstarted_stage(stage: _Stage, mode: str) -> None:
    plan = stage.plan()
    if mode == "staged":
        update_meta_fields(str(stage.member), {}, remove_keys=("monitor_stage_held",))
    elif mode == "already_settled":
        cleanup_staged_monitor(str(stage.member), held=True)
        # Older held cleanup also removed the owner index.
        clear_staged_owner_index(stage.monitor_id)
    elif mode == "missing_starter":
        shutil.rmtree(stage.starter)
        plan.artifact_dirs.remove(stage.starter)
    elif mode == "missing_handoff":
        (stage.starter / STAGED_HANDOFF_FILENAME).unlink()
    before = tool_run_show(stage.run_id)["run"]
    result = _wipe_execute.execute_wipe_plan(plan)
    assert not result.errors
    assert result.killed_processes == 0
    assert result.artifact_dirs_removed == plan.artifact_dirs
    assert not stage.starter.exists() and not stage.member.exists()
    assert read_staged_handoff(str(stage.starter)) is None
    assert read_staged_owner_index(stage.monitor_id) is None
    run = tool_run_show(stage.run_id)["run"]
    assert run["terminal_cause"] == "stop_requested"
    assert "command was not run" in run["diagnostics"]
    if mode == "already_settled":
        assert run == before


@pytest.mark.parametrize("fallback", [False, True])
def test_refuse_starter_outside_plan(stage: _Stage, fallback: bool) -> None:
    if fallback:
        update_meta_fields(
            str(stage.member), {}, remove_keys=("monitor_starter_artifacts_dir",)
        )
    plan = WipePlan("acme--mon", artifact_dirs={stage.member}, names={"acme--mon"})
    stage.assert_blocked(plan, "outside the wipe plan")


def test_refuse_busy_adoption(stage: _Stage) -> None:
    with acquire_adoption_lock(stage.starter) as acquired:
        assert acquired
        stage.assert_blocked(stage.plan(), "is in progress")


def test_refuse_proc_submitted_after_discovery(
    stage: _Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    discard = _wipe_monitors.discard_unstarted_stages

    def submit_then_discard(
        targets: dict[Path, _wipe_monitors.MonitorTarget], plan: WipePlan
    ) -> None:
        reserve_proc(
            ProcReserve(
                proc_id=stage.monitor_id,
                label="monitor",
                argv=["true"],
                cwd=str(stage.member),
                created_at=NOW,
                log_path=str(stage.member / "live_reply.md"),
                log_owner="artifacts",
                origin="monitor",
                project="proj",
                proc_name="acme--mon",
                request_fingerprint="monitor-start",
                reserved_by="starter",
            )
        )
        discard(targets, plan)

    monkeypatch.setattr(_wipe_monitors, "discard_unstarted_stages", submit_then_discard)
    stage.assert_blocked(stage.plan(), "owner changed during forced reuse")


def test_refuse_member_with_pid(stage: _Stage) -> None:
    update_meta_fields(str(stage.member), {"pid": os.getpid()})
    stage.assert_blocked(stage.plan(), "has no confirmed proc owner")


def test_refuse_replaced_stage_even_without_starter_record(stage: _Stage) -> None:
    (stage.starter / STAGED_HANDOFF_FILENAME).unlink()
    plan = stage.plan()
    targets = _wipe_monitors.discover_monitors(plan)
    update_meta_fields(str(stage.member), {"monitor_staged_id": str(uuid4())})
    with pytest.raises(ValueError, match="owner changed during forced reuse"):
        _wipe_monitors.discard_unstarted_stages(targets, plan)
    assert read_staged_owner_index(stage.monitor_id) is not None
    assert tool_run_show(stage.run_id)["run"]["state"] == "created"


def test_refuse_live_starter_after_stop_barrier(stage: _Stage) -> None:
    # A legacy running marker can still prove liveness without a metadata
    # pid that the ordinary stop path could signal.
    update_meta_fields(str(stage.starter), {}, remove_keys=("pid",))
    pid = os.getpid()
    (stage.starter / "running.json").write_text(
        json.dumps({"pid": pid, "process_identity": process_identity_token(pid)})
    )
    stage.assert_blocked(stage.plan(), "starter is still alive")


@pytest.mark.parametrize("field", ["monitor_id", "staged_id"])
def test_refuse_mismatched_staged_record(stage: _Stage, field: str) -> None:
    handoff = read_staged_handoff(str(stage.starter))
    assert handoff is not None
    if field == "monitor_id":
        handoff["payload"][field] = "abc123def456"
    else:
        handoff[field] = str(uuid4())
    (stage.starter / STAGED_HANDOFF_FILENAME).write_text(json.dumps(handoff))
    stage.assert_blocked(stage.plan(), "owner changed during forced reuse")


def test_discard_with_adoption_lock_does_not_relock(stage: _Stage) -> None:
    def discard() -> None:
        with acquire_adoption_lock(stage.starter) as acquired:
            assert acquired
            cleanup_staged_monitor(
                str(stage.member), held=False, handoff_lock_held=True
            )

    thread = threading.Thread(target=discard, daemon=True)
    thread.start()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert read_staged_handoff(str(stage.starter)) is None
    assert "monitor_stage_held" not in json.loads(
        (stage.member / "agent_meta.json").read_text()
    )
    record = read_monitor_marker("proj", str(stage.member))
    assert record and record.monitor_state == "failed" and record.settled
