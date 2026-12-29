"""The ``process_exit`` trigger starts ``stale_running_cleanup`` only for work.

Every case drives the shipped hooks-lane job through its real preflight. A real
sweep stands in for the job process.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from sase.ace.scheduler.stale_running_cleanup import cleanup_stale_running_entries
from sase.agent.cut_off import CutOffRun, save_cut_off_note
from sase.agent.hijack import ledger
from sase.agent.hijack._recover_reconcile_pending import add_pending_repair
from sase.axe import process_exit_snapshot as snapshot_module
from sase.axe.chop_policy import record_chop_checkpoint_event
from sase.axe.config import AxeConfig, ChopConfig, LumberjackConfig
from sase.axe.lumberjack import Lumberjack
from sase.core.paths import sase_projects_dir, sase_subdir
from sase.core.process_identity import process_identity_token
from sase.core.time import get_timezone
from sase.procs import runner as proc_runner
from sase.procs.models import Proc
from sase.procs.store import append_proc
from sase.running_field import WorkspaceClaim, get_claimed_workspaces
from tests._axe_default_chop_triggers_helpers import default_chop, tick
from tests._axe_lumberjack_fixtures import streamed_ok

#: No process has this PID, whatever the machine is doing.
DEAD_PID = 2**22 + 7
JOB = "stale_running_cleanup"


@pytest.fixture(autouse=True)
def _fresh_routine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(snapshot_module, "_dead_since", {})
    monkeypatch.setattr(snapshot_module, "_PARSED", {})


class Routine:
    """The hooks routine, seen from this one job, on a clock of its own."""

    def __init__(self) -> None:
        self.job = default_chop("hooks", JOB)
        self.now = datetime.now(get_timezone())

    def tick(self, seconds: float = 5) -> str | None:
        """Move on and return why the job starts, or ``None`` if it does not."""
        self.now += timedelta(seconds=seconds)
        result = tick("hooks", self.job, now=self.now)
        assert result.outcome in ("fire", "skip"), result.reason
        if result.outcome == "skip":
            return None
        record_chop_checkpoint_event(
            "hooks", self.job.name, result, "observed", now=self.now
        )
        return result.reason

    def starts(self, seconds: int) -> int:
        """Return how many ticks start the job in the next *seconds*."""
        return sum(self.tick() is not None for _ in range(seconds // 5))

    def settle(self) -> None:
        """Let the first start and every grace period pass."""
        self.starts(180)
        while self.tick() is None:
            pass


@pytest.fixture
def routine() -> Routine:
    routine = Routine()
    routine.settle()
    return routine


def _claim(
    pid: int, *, project: str = "proj", spec_head: str = "", **fields: Any
) -> Path:
    spec = sase_projects_dir() / project / f"{project}.sase"
    spec.parent.mkdir(parents=True, exist_ok=True)
    claim = WorkspaceClaim(
        **{
            "workspace_num": 12,
            "workflow": "ace(run)-1",
            "cl_name": project,
            "pid": pid,
            "artifacts_timestamp": None,
        }
        | fields
    )
    spec.write_text(f"{spec_head}NAME: {project}\n\nRUNNING:\n{claim.to_line()}\n")
    return spec


def _hijack(state: str, **fields: Any) -> Path:
    record = ledger.new_requested_record(
        hijack_id=f"hijack-{state}", agent_name="worker", artifacts_dir="/gone"
    ) | {"state": state, **fields}
    path = ledger.hijack_record_path(record["hijack_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def _proc(pid: int | None, **fields: Any) -> None:
    append_proc(
        Proc.from_dict(
            {
                "proc_id": "p1",
                "kind": "detached",
                "label": "work",
                "command": ["work"],
                "cwd": "/",
                "origin": "cli",
                "status": "running",
                "created_at": "2026-01-01T00:00:00Z",
                "pid": pid,
                "log_path": "/dev/null",
                **fields,
            }
        )
    )


def test_backstop_in_checks_stays_unconditional(routine: Routine) -> None:
    assert routine.job.trigger == {"provider": "process_exit", "max_quiet": "60s"}
    assert default_chop("checks", JOB).trigger == {"provider": "always"}


@patch("sase.axe.chop_runner.stream_chop_script")
@patch("sase.axe.chop_runner.discover_chop_script", return_value=Path("/fake"))
@patch("sase.axe.check_cycles.find_all_patches", return_value=[])
def test_idle_tick_starts_no_job(
    _find: MagicMock, _discover: MagicMock, stream: MagicMock
) -> None:
    _claim(os.getpid())
    stream.side_effect = streamed_ok()
    lane = Lumberjack(
        "hooks",
        LumberjackConfig(
            name="hooks",
            description="Fast lane fixture",
            interval=5,
            chops=[default_chop("hooks", JOB)],
        ),
        AxeConfig(
            max_hook_runners=3,
            max_agent_runners=3,
            zombie_timeout_seconds=3600,
            query="",
        ),
    )
    lane._run_tick()
    assert stream.call_count == 1

    with patch.object(subprocess, "Popen", side_effect=AssertionError("started")):
        lane._run_tick()
    assert stream.call_count == 1


def test_silent_death_is_cleaned_up_on_the_next_tick(routine: Routine) -> None:
    worker = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    try:
        spec = _claim(worker.pid)
        before = spec.stat().st_mtime_ns
        assert routine.tick() is None

        worker.kill()
        worker.wait()
        assert spec.stat().st_mtime_ns == before
        assert routine.tick()
        assert cleanup_stale_running_entries() == 1
        assert not get_claimed_workspaces(str(spec))
    finally:
        worker.kill()
        worker.communicate()


def test_claim_in_its_grace_period_is_retried_on_every_tick(routine: Routine) -> None:
    _claim(DEAD_PID)
    assert routine.starts(115) == 23


def test_kept_dead_claim_starts_the_job_only_every_max_quiet(routine: Routine) -> None:
    _claim(DEAD_PID, pinned=True)
    routine.settle()

    assert routine.starts(55) == 0
    assert "max_quiet" in (routine.tick() or "")
    assert routine.starts(600) == 10


def test_routine_restart_remembers_how_long_owners_are_dead(
    routine: Routine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _claim(DEAD_PID, pinned=True)
    routine.settle()
    monkeypatch.setattr(snapshot_module, "_dead_since", {})
    assert routine.starts(55) == 0


def test_disabled_project_counts(routine: Routine) -> None:
    _claim(DEAD_PID, project="closed", spec_head="PROJECT_STATUS: disabled\n")
    assert routine.tick()


def test_dead_proc_row_starts_the_job(routine: Routine) -> None:
    _proc(os.getpid(), kind="tui")
    routine.settle()
    assert routine.tick() is None

    with patch.object(proc_runner, "is_process_running", return_value=False):
        assert routine.tick()


def test_unclaimed_proc_row_starts_the_job_after_its_grace_period(
    routine: Routine,
) -> None:
    _proc(None, created_at=datetime.now(UTC).isoformat())
    assert routine.tick() is None
    with patch.object(proc_runner, "_age_seconds", return_value=61.0):
        assert routine.tick()


@pytest.mark.parametrize("source", ["note", "repair", "resolving"])
def test_settling_work_starts_the_job_on_every_tick(
    routine: Routine, source: str
) -> None:
    if source == "note":
        run = CutOffRun(project_file="/p/p.sase", artifacts_dir="/a", turn_dir="/a")
        assert save_cut_off_note(run)
    elif source == "repair":
        add_pending_repair("hijack-1")
    else:
        _hijack("resolving")
    assert routine.starts(600) == 120


def test_long_lived_latch_does_not_keep_the_job_running(routine: Routine) -> None:
    owner = {
        "owner_pid": os.getpid(),
        "owner_identity": process_identity_token(os.getpid()),
    }
    path = _hijack("latched", latched_at="2026-01-01T00:00:00+00:00", **owner)
    assert routine.tick()
    assert routine.starts(55) == 0

    # The sweep notes its own reason in a record that it keeps.
    record = json.loads(path.read_text())
    path.write_text(json.dumps(record | {"error": "owner is uncertain"}))
    routine.settle()
    assert routine.tick() is None

    path.write_text(json.dumps(record | {"owner_pid": DEAD_PID}))
    assert routine.starts(60) == 12


def test_stop_without_an_orchestrator_settles_and_then_goes_quiet(
    routine: Routine,
) -> None:
    _hijack("stopping", updated_at=routine.now.isoformat())
    assert routine.starts(235) == 47
    routine.settle()
    assert routine.starts(55) == 0


@pytest.mark.parametrize("source", ["claims", "procs", "hijacks", "repairs", "notes"])
def test_unreadable_input_starts_the_job(routine: Routine, source: str) -> None:
    unreadable = {
        "claims": sase_projects_dir() / "proj" / "proj.sase",
        "procs": sase_subdir("procs") / "procs.jsonl",
        "hijacks": sase_subdir("agent_hijacks") / "h1.json",
        "repairs": sase_subdir("agent_hijacks") / "pending_recovery_repairs.json",
        "notes": sase_subdir("axe") / "cut_off_runs",
    }[source]
    unreadable.parent.mkdir(parents=True, exist_ok=True)
    if source == "notes":
        unreadable.write_text("not a directory")
    else:
        unreadable.unlink(missing_ok=True)
        unreadable.mkdir()
    for _ in range(3):
        assert "failing open" in (routine.tick() or "")


def test_unchanged_files_are_parsed_once(routine: Routine) -> None:
    _claim(os.getpid())
    routine.tick()
    with patch(
        "sase.core.agent_launch_claims.list_workspace_claims_from_content",
        side_effect=AssertionError("parsed again"),
    ):
        assert routine.tick() is None


def test_doctor_reports_an_unreadable_input() -> None:
    from sase.axe.chop_policy import check_chop_trigger_runtime

    job = ChopConfig(
        name="audit",
        description="",
        trigger={"provider": "process_exit", "max_quiet": "60s"},
    )
    assert check_chop_trigger_runtime(job) is None
    spec = _claim(DEAD_PID)
    spec.unlink()
    spec.mkdir()
    assert "could not be read" in (check_chop_trigger_runtime(job) or "")
