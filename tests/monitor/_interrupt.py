"""A real monitor to interrupt: real supervisor, real processes, real claim.

Only the follow-up's agent launch is faked. The supervisor is a detached
process, so the fake reaches it through ``sitecustomize`` on ``PYTHONPATH`` and
appends every launch to a file the test reads back.
"""

from __future__ import annotations

import json
import os
import shlex
import signal
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from sase.axe.run_agent_helpers_artifacts import update_meta_field
from sase.continuation_capture.rollout import (
    MONITOR_CONTINUATION_PROTOCOL_RECORDS_V1,
)
from sase.monitor.interrupt import InterruptResult, interrupt_monitor
from sase.monitor.models import MonitorRecord
from sase.monitor.start_claim import claim_monitor_workspace
from sase.monitor.store import read_monitor_marker
from sase.monitor_interrupt import MonitorInterrupt, save_interrupt
from sase.procs.request import ProcSubmitRequest
from sase.procs.submission import submit_proc_request
from sase.running_field import WorkspaceClaim, get_claimed_workspaces
from tests._load_tolerant import LOAD_TOLERANT_TIMEOUT

from ._fixtures import make_starter_agent, write_project_file

MONITOR_ID = "abc123def456"
BEAD = "demo-1"
NOTE = "demo-1:000007:note_added"
TIMESTAMP = "20260812120000"
STARTER_PID = 99_999_998

_FAKE_LAUNCH = """\
import json, os, sys
if os.environ.get("TEST_SPAWN_LOG") and any(
    part.endswith("supervisor_bootstrap.py") for part in sys.orig_argv
):
    import sase.monitor.followup as followup
    from sase.agent._agent_session_attach_types import AgentSessionAttachLaunchPlan
    from sase.agent.launch_types import AgentLaunchResult

    def plan(*_args, **_kwargs):
        return AgentSessionAttachLaunchPlan(
            **json.loads(os.environ["TEST_ATTACH_PLAN"])
        )

    def spawn(**kwargs):
        with open(os.environ["TEST_SPAWN_LOG"], "a", encoding="utf-8") as log:
            log.write(json.dumps({key: kwargs.get(key) for key in (
                "prompt", "workspace_dir", "workspace_num")}) + "\\n")
        return AgentLaunchResult(
            pid=99999999, workspace_num=kwargs["workspace_num"],
            workspace_dir=kwargs["workspace_dir"], output_path="",
            artifacts_dir="", agent_name="acme--1")

    followup.resolve_agent_session_attach_plan = plan
    followup.spawn_agent_subprocess = spawn
"""


@dataclass
class InterruptWorld:
    """One lane whose agent is waiting on a monitor."""

    tmp_path: Path
    workspace: Path
    artifacts_dir: str = ""
    project_file: str = ""

    def start(
        self, script: str, *, interrupted_first: bool = False, **meta: Any
    ) -> MonitorRecord:
        """Start *script* as the lane's monitor, the way ``launch_monitor`` does.

        *interrupted_first* saves a request before the supervisor exists, as an
        interrupt does while the monitor is still staged.
        """
        self.project_file = write_project_file(
            "proj",
            workspace_dir=str(self.workspace),
            running_claims=[
                WorkspaceClaim(
                    3, "ace-run", "acme", pid=STARTER_PID, artifacts_timestamp="old"
                )
            ],
        )
        fields: dict[str, Any] = {
            "agent_session": "acme",
            "agent_session_role": "monitor",
            "bead_id": BEAD,
            "monitor_id": MONITOR_ID,
            "monitor_command": "just check",
            "monitor_cwd": str(self.workspace),
            "monitor_reason": "verify",
            "monitor_timeout_seconds": 600.0,
            "monitor_state": "running",
            "monitor_settled": False,
            "cl_name": "acme",
            "workspace_dir": str(self.workspace),
            "workspace_num": 3,
            "monitor_continuation_protocol": MONITOR_CONTINUATION_PROTOCOL_RECORDS_V1,
            **meta,
        }
        self.artifacts_dir = make_starter_agent(
            "proj", TIMESTAMP, "acme--mon", **fields
        )
        if interrupted_first:
            assert save_interrupt(self.artifacts_dir, interrupt_request())

        def after_ack(proc: Any) -> None:
            update_meta_field(self.artifacts_dir, "pid", proc.pid)
            update_meta_field(
                self.artifacts_dir, "monitor_supervisor_identity", proc.supervisor_id
            )
            claim = claim_monitor_workspace(
                self.project_file,
                3,
                supervisor_pid=proc.pid,
                transfer_from_pid=STARTER_PID,
                artifacts_timestamp=TIMESTAMP,
                cl_name="acme",
            )
            assert claim.result.success, claim.result.error

        submit_proc_request(
            ProcSubmitRequest(
                argv=["/bin/sh", "-c", script],
                label="just check",
                cwd=self.workspace,
                origin="monitor",
                proc_id=MONITOR_ID,
                project="proj",
                workspace_num=3,
                cl_name="acme",
                log_path=Path(self.artifacts_dir) / "live_reply.md",
                log_owner="artifacts",
                artifacts_dir=self.artifacts_dir,
                workspace_claim={
                    "project_file": self.project_file,
                    "workspace_num": 3,
                    "workflow": "ace-monitor",
                    "cl_name": "acme",
                },
                followup={"kind": "monitor"},
            ),
            after_ack=after_ack,
        )
        return self.record

    @property
    def record(self) -> MonitorRecord:
        record = read_monitor_marker("proj", self.artifacts_dir)
        assert record is not None
        return record

    @property
    def meta(self) -> dict[str, Any]:
        return json.loads((Path(self.artifacts_dir) / "agent_meta.json").read_text())

    @property
    def done(self) -> dict[str, Any]:
        return json.loads((Path(self.artifacts_dir) / "done.json").read_text())

    def interrupt(self, note: str = NOTE) -> InterruptResult:
        return interrupt_monitor(self.record, interrupt_request(note))

    def spawns(self) -> list[dict[str, Any]]:
        log = self.tmp_path / "spawns.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text().splitlines()]

    def wait_settled(self) -> None:
        wait_until(
            lambda: (Path(self.artifacts_dir) / "done.json").exists(),
            "the monitor never settled",
        )

    def wait_file(self, name: str) -> str:
        path = self.workspace / name
        wait_until(
            lambda: path.exists() and path.read_text().endswith("\n"),
            f"the command never wrote {name}",
        )
        return path.read_text().strip()

    def claim(self) -> WorkspaceClaim | None:
        return next(
            (
                claim
                for claim in get_claimed_workspaces(self.project_file)
                if claim.workspace_num == 3
            ),
            None,
        )


def interrupt_request(note: str = NOTE) -> MonitorInterrupt:
    return MonitorInterrupt(
        monitor_id=MONITOR_ID,
        bead_id=BEAD,
        note_event_id=note,
        actor="owner",
        origin="human",
        noted_at="2026-08-12T14:10:00Z",
    )


def python_command(source: str) -> str:
    """Return a shell command that runs *source* as the group's leader."""
    return f"exec {shlex.quote(sys.executable)} -c {shlex.quote(source)}"


def stubborn(ready: str) -> str:
    """Python source that ignores SIGTERM, then says it is *ready*."""
    return (
        "import os, signal, time, pathlib\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"pathlib.Path({ready!r}).write_text(f'{{os.getpid()}}\\n')\n"
        "time.sleep(600)\n"
    )


def wait_until(
    condition: Callable[[], bool], message: str, timeout: float = LOAD_TOLERANT_TIMEOUT
) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, message
        time.sleep(0.02)  # sase-test-wait: poll markers written by real processes


def make_interrupt_world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> InterruptWorld:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    for name in ("SASE_AGENT", "SASE_AGENT_NAME", "SASE_ARTIFACTS_DIR"):
        monkeypatch.delenv(name, raising=False)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    fakes = tmp_path / "fakes"
    fakes.mkdir()
    (fakes / "sitecustomize.py").write_text(_FAKE_LAUNCH, encoding="utf-8")
    monkeypatch.setenv(
        "PYTHONPATH",
        os.pathsep.join(
            part for part in (str(fakes), os.environ.get("PYTHONPATH")) if part
        ),
    )
    monkeypatch.setenv("TEST_SPAWN_LOG", str(tmp_path / "spawns.jsonl"))
    monkeypatch.setenv(
        "TEST_ATTACH_PLAN",
        json.dumps(
            {
                "parent_arg": "acme",
                "suffix_arg": "@",
                "parent_name": "acme--0",
                "parent_base": "acme",
                "parent_timestamp": TIMESTAMP,
                "parent_artifacts_dir": None,
                "role_suffix": "--1",
                "agent_name": "acme--1",
                "agent_session_role": "code",
                "parent_agent_session_member_name": "acme--0",
                "parent_agent_session_role_suffix": "--0",
                "parent_needs_rename": False,
                "parent_project_name": "proj",
                "parent_is_running": False,
                "parent_cl_name": "acme",
                "parent_workspace_dir": str(workspace),
                "parent_workspace_num": 3,
            }
        ),
    )
    return InterruptWorld(tmp_path=tmp_path, workspace=workspace)


def kill_leftovers(world: InterruptWorld) -> None:
    """End whatever a failed test left running in its commands' groups."""
    for path in world.workspace.glob("*.pid"):
        try:
            os.kill(int(path.read_text()), signal.SIGKILL)
        except (OSError, ValueError):
            pass
