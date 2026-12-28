"""Watched commands on a machine whose boots the test decides.

The monitors, their policies, their claims, the delivery receipts and the restart
record are real. Only the follow-up agent is not started. Instead, its launch is
noted in a file, so a test can count launches across processes.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from sase.agent._agent_session_attach_types import AgentSessionAttachLaunchPlan
from sase.agent.launch_types import AgentLaunchResult
from sase.continuation_capture import (
    persist_frozen_outcome_policy,
    persist_monitor_start_intent_best_effort,
)
from sase.core.continuation_facade import freeze_continuation_policy
from sase.core.continuation_wire import CONTINUATION_WIRE_SCHEMA_VERSION
from sase.monitor.models import MonitorRecord
from sase.monitor.reconcile import reconcile_dead_supervisor
from sase.monitor.resume import MonitorResumeResult, resume_monitor
from sase.monitor.store import read_monitor_marker
from sase.notifications.models import Notification
from sase.notifications.store import load_notifications
from sase.reboot.readiness import Readiness
from sase.reboot.recovery import RecoveryPass, recover
from sase.running_field import WorkspaceClaim, get_claimed_workspaces
from tests._reboot_helpers import PROJECT, Agents, Machine, project_file_of
from tests._reboot_replay_helpers import DEAD_PID

WORKSPACE = 12
MONITOR_ID = "abc123def456"
RESUME = "sase monitor resume abc123"
SHOW = "sase monitor show abc123"


class Commands:
    """Monitors on a :class:`Machine`, and the launches that follow them."""

    def __init__(
        self, machine: Machine, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.machine = machine
        self.agents = Agents(machine, root)
        #: What is in the way of an agent, by its provider.
        self.blockers: dict[str, str] = {}
        #: Why no agent can be started, if that is so.
        self.launch_error: Exception | None = None
        self._launches = root / "launches.jsonl"
        for target, value in (
            ("sase.monitor.reconcile._current_boot_id", lambda: machine.boot_id),
            ("sase.monitor.followup.spawn_agent_subprocess", self._spawn),
            ("sase.monitor.followup.resolve_agent_session_attach_plan", _attach_plan),
            ("sase.agent.bead_cancel.cancel_stops_agents", lambda: False),
        ):
            monkeypatch.setattr(target, value)
        monkeypatch.setattr(
            Readiness, "of_provider", lambda _self, name: self.blockers.get(name)
        )

    def watch(
        self,
        *,
        command: str = "just build",
        next_action: str | None = "Fix the build.",
        output: str = "half way\n",
        freeze: dict[str, Any] | None = None,
        **meta: Any,
    ) -> Path:
        """Write a session whose agent is done, and whose monitor runs *command*.

        *freeze* is what else its outcome policy is made from.
        """
        starter = self.agents.agent(
            "acme--0",
            workspace=None,
            saved_start=False,
            files={"done.json": {"outcome": "completed", "name": "acme--0"}},
            agent_session="acme",
        )
        supervisor = f"{self.machine.boot_id}:77"
        facts = {
            "agent_session": "acme",
            "agent_session_role": "monitor",
            "turn_kind": "monitor",
            "cl_name": "acme",
            "llm_provider": "claude",
            "model": "claude-sonnet-5",
            "workspace_dir": str(self.agents.workspace),
            "parent_timestamp": starter.name,
            "pid": DEAD_PID,
            "process_identity": None,
            "run_started_at": "2027-01-15T12:00:00+00:00",
            "monitor_id": MONITOR_ID,
            "monitor_state": "running",
            "monitor_command": command,
            "monitor_cwd": str(self.agents.workspace),
            "monitor_reason": "see how it goes",
            "monitor_next_output": "auto",
            "monitor_start_status": "BUILDING",
            "monitor_stop_status": "BUILT",
            "monitor_supervisor_identity": supervisor,
            "monitor_continuation_protocol": "records_v1",
            **({"monitor_next_action": next_action} if next_action else {}),
            **meta,
        }
        monitor = self.agents.agent(
            "acme--mon", launched=False, workspace=WORKSPACE, **facts
        )
        (monitor / "live_reply.md").write_text(output, encoding="utf-8")
        policy = {
            "schema_version": CONTINUATION_WIRE_SCHEMA_VERSION,
            "shared_next": next_action,
            **(freeze or {}),
        }
        persist_frozen_outcome_policy(str(monitor), freeze_continuation_policy(policy))
        persist_monitor_start_intent_best_effort(
            artifacts_dir=str(monitor),
            monitor_id=MONITOR_ID,
            member_agent_name="acme--mon",
            project_name=PROJECT,
            command=command,
            cwd=str(self.agents.workspace),
            next_action=next_action,
            next_model=None,
            next_output="auto",
            request_fingerprint="",
            starter_agent="acme--0",
        )
        claim = WorkspaceClaim(WORKSPACE, "ace-monitor", "acme", DEAD_PID, monitor.name)
        with project_file_of(monitor).open("a", encoding="utf-8") as stream:
            stream.write(claim.to_line() + "\n")
        self.agents.touch(monitor)
        return monitor

    # --- What happens to them -----------------------------------------------

    def settle(self, monitor: Path) -> MonitorRecord:
        """Do what the first reader after the restart does."""
        record = read_monitor_marker(PROJECT, str(monitor))
        assert record is not None
        settled = reconcile_dead_supervisor(record, get_monitor=read_monitor_marker)
        self.agents.touch(monitor)
        return settled

    def resume(self, monitor: Path) -> MonitorResumeResult:
        """Do what a person does with ``sase monitor resume``."""
        return resume_monitor(self.settle(monitor))

    def tick(self) -> RecoveryPass:
        return recover(self.machine.store, seconds=90)

    def _spawn(self, **options: Any) -> AgentLaunchResult:
        if self.launch_error is not None:
            raise self.launch_error
        launch = {
            "name": options["extra_env"]["SASE_MONITOR_DELIVERY_IDENTITY"],
            "prompt": options["prompt"],
            "workspace": options["workspace_num"],
            "env": options["extra_env"],
        }
        with self._launches.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(launch) + "\n")
        return AgentLaunchResult(
            pid=os.getpid(),
            workspace_num=options["workspace_num"],
            workspace_dir=options["workspace_dir"],
            output_path="",
            artifacts_dir="",
            agent_name=launch["name"],
        )

    # --- What is there to see -----------------------------------------------

    def launches(self) -> list[dict[str, Any]]:
        """Return every follow-up agent that was started, by any process."""
        if not self._launches.exists():
            return []
        lines = self._launches.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    def prompt(self) -> str:
        (launch,) = self.launches()
        return str(launch["prompt"])

    def claim(self, monitor: Path) -> WorkspaceClaim | None:
        claims = get_claimed_workspaces(str(project_file_of(monitor)))
        return next((c for c in claims if c.artifacts_timestamp == monitor.name), None)

    def outcome(self) -> tuple[str, str]:
        """Return how the monitor stands in the restart record, and why."""
        return self.machine.outcomes()["acme--mon"]


def _attach_plan(*_args: object, **_options: object) -> AgentSessionAttachLaunchPlan:
    """Say who comes next in the session, whose files here are too few to ask."""
    return AgentSessionAttachLaunchPlan(
        parent_arg="acme",
        suffix_arg="@",
        parent_name="acme--0",
        parent_base="acme",
        parent_timestamp="20270115120001",
        parent_artifacts_dir="",
        role_suffix="--1",
        agent_name="acme--1",
        agent_session_role="code",
        parent_agent_session_member_name="acme--0",
        parent_agent_session_role_suffix="--0",
        parent_needs_rename=False,
        parent_project_name=PROJECT,
        parent_is_running=False,
        parent_cl_name="acme",
        parent_workspace_dir=None,
        parent_workspace_num=None,
    )


def meta_of(monitor: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(
        (monitor / "agent_meta.json").read_text(encoding="utf-8")
    )
    return loaded


def result_of(monitor: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(
        (monitor / "done.json").read_text(encoding="utf-8")
    )
    return loaded


def notices(sender: str) -> list[Notification]:
    rows = load_notifications(include_dismissed=True)
    return [row for row in rows if row.sender == sender]


@pytest.fixture
def commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Commands:
    """A machine that runs, and whose service host has never started."""
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    machine = Machine(monkeypatch)
    machine.boot("a")
    machine.now += 3600
    return Commands(machine, tmp_path, monkeypatch)
