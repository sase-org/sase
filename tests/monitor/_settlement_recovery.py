"""A monitor whose supervisor can be killed at any settlement write.

:class:`Settlement` runs the real ``finish_monitor`` against real marker files
and the real delivery store. Only the follow-up's name resolution and its
process spawn are faked, so a test can count spawns and choose whether the child
ever registers itself.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

import sase.monitor.followup as followup_module
import sase.monitor.launch_evidence as launch_evidence_module
import sase.monitor.reconcile as reconcile_module
import sase.monitor.supervise_finish as supervise_finish_module
from sase.agent._agent_session_attach_types import AgentSessionAttachLaunchPlan
from sase.agent.launch_types import AgentLaunchResult
from sase.continuation_capture.rollout import (
    MONITOR_CONTINUATION_PROTOCOL_RECORDS_V1,
)
from sase.monitor.continuation_delivery import (
    DELIVERY_CRASH_ENV,
    adopt_ordinary_continuation_delivery,
    continuation_delivery_env,
)
from sase.monitor.delivery import load_delivery_records
from sase.monitor.output import OutputCapture
from sase.running_field import WorkspaceClaim

from ._fixtures import (
    DEAD_PID,
    make_starter_agent,
    patch_project_records,
    write_project_file,
)

MONITOR_TIMESTAMP = "20260812120000"
CHILD_TIMESTAMP = "20260812120500"
CHILD_NAME = "acme--1"
#: Long before the monitor, so it belongs to the current boot by default.
BOOT_TIME = datetime(2026, 8, 1, tzinfo=UTC)
#: After the monitor's dispatch window, however slowly the test ran.
PAST_DISPATCH_GRACE = timedelta(
    seconds=launch_evidence_module.FOLLOWUP_DISPATCH_GRACE_SECONDS + 1
)


class SupervisorDied(BaseException):
    """Stands in for SIGKILL: nothing in the settlement path may catch it."""


@dataclass(frozen=True)
class CommandOutcome:
    """How the monitored command ended."""

    state: str
    exit_code: int | None
    timeout_kind: str | None = None


COMMAND_OUTCOMES = (
    CommandOutcome("completed", 0),
    CommandOutcome("failed", 1),
    CommandOutcome("timeout", -15, "total"),
)


@dataclass
class Settlement:
    """One monitor member, and what its settlement did to the outside world."""

    artifacts_dir: str
    project_file: str
    monkeypatch: pytest.MonkeyPatch
    #: Artifact dirs the lane's index query returns, read live from disk.
    members: list[str]
    child_registers: bool = True
    spawns: list[dict[str, Any]] = field(default_factory=list)

    @property
    def meta(self) -> dict[str, Any]:
        return self._read("agent_meta.json")

    @property
    def done(self) -> dict[str, Any]:
        return self._read("done.json")

    @property
    def workflow_status(self) -> str:
        return str(self._read("workflow_state.json")["status"])

    @property
    def delivery(self) -> dict[str, Any]:
        [record] = load_delivery_records(self.artifacts_dir)
        return record

    def files(self) -> dict[str, bytes]:
        """Return every settlement file's exact bytes."""
        root = Path(self.artifacts_dir)
        return {
            str(path.relative_to(root)): path.read_bytes()
            for path in sorted(root.rglob("*"))
            if path.is_file() and path.suffix != ".lock"
        }

    def update_meta(self, **fields: object) -> None:
        path = Path(self.artifacts_dir) / "agent_meta.json"
        path.write_text(json.dumps({**self.meta, **fields}), encoding="utf-8")

    def finish(self, outcome: CommandOutcome, *, error: str | None = None) -> None:
        """Settle the monitor the way its supervisor does."""
        capture = OutputCapture()
        capture.append_bytes(b"command output\n")
        supervise_finish_module.finish_monitor(
            self.artifacts_dir,
            self.meta,
            monitor_state=outcome.state,  # type: ignore[arg-type]
            exit_code=outcome.exit_code,
            elapsed_seconds=12.5,
            capture=capture,
            error=error,
            timeout_kind=outcome.timeout_kind,  # type: ignore[arg-type]
            retention=None,
        )

    def finish_and_die(self, outcome: CommandOutcome, boundary: str) -> None:
        """Settle until *boundary*'s write has landed, then die."""
        with self.monkeypatch.context() as patch:
            BOUNDARIES[boundary](patch)
            with pytest.raises(BaseException) as died:
                self.finish(outcome)
        assert not isinstance(died.value, Exception), died.value
        # Hold the clock there, so a slow host cannot outlast the dispatch grace.
        died_at = datetime.now(UTC)
        self.monkeypatch.setattr(launch_evidence_module, "_utc_now", lambda: died_at)

    def child_adopts(self) -> None:
        """Claim the delivery the way a follow-up does before calling a provider."""
        adopt_ordinary_continuation_delivery(
            env=continuation_delivery_env(
                self.artifacts_dir, self.delivery["key"], CHILD_NAME
            ),
            agent_name=CHILD_NAME,
        )

    def wait_out_the_dispatch(self) -> None:
        """Move the clock past the point where a child may still be starting."""
        self.monkeypatch.setattr(
            launch_evidence_module,
            "_utc_now",
            lambda: datetime.now(UTC) + PAST_DISPATCH_GRACE,
        )

    def restart_machine(self) -> None:
        """Put the machine's last restart after everything recorded so far."""
        booted = datetime.now(UTC) + timedelta(seconds=1)
        for module in (reconcile_module, launch_evidence_module):
            self.monkeypatch.setattr(module, "current_boot_time_utc", lambda: booted)

    def _read(self, name: str) -> dict[str, Any]:
        data = json.loads((Path(self.artifacts_dir) / name).read_text("utf-8"))
        assert isinstance(data, dict)
        return data


def make_settlement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    **meta: object,
) -> Settlement:
    """Create a running monitor whose supervisor process is already gone."""
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    for name in ("SASE_AGENT_NAME", DELIVERY_CRASH_ENV):
        monkeypatch.delenv(name, raising=False)
    for module in (reconcile_module, launch_evidence_module):
        monkeypatch.setattr(module, "current_boot_time_utc", lambda: BOOT_TIME)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    project_file = write_project_file(
        "proj",
        workspace_dir=str(workspace),
        running_claims=[
            WorkspaceClaim(
                3,
                "ace-monitor",
                "acme",
                pid=DEAD_PID,
                artifacts_timestamp=MONITOR_TIMESTAMP,
            )
        ],
    )
    fields: dict[str, object] = {
        "agent_session": "acme",
        "agent_session_role": "monitor",
        "monitor_id": "abc123def456",
        "monitor_command": "just check",
        "monitor_cwd": str(workspace),
        "monitor_reason": "verify",
        "monitor_start_status": "TESTING",
        "monitor_stop_status": "TESTED",
        "monitor_timeout_seconds": 30.0,
        "monitor_next_action": "Report that it finished.",
        "monitor_state": "running",
        "monitor_settled": False,
        "run_started_at": "2026-08-12T16:00:00+00:00",
        "cl_name": "acme",
        "workspace_dir": str(workspace),
        "workspace_num": 3,
        "pid": DEAD_PID,
        "monitor_continuation_protocol": MONITOR_CONTINUATION_PROTOCOL_RECORDS_V1,
    }
    fields.update(meta)
    artifacts_dir = make_starter_agent("proj", MONITOR_TIMESTAMP, "acme--mon", **fields)
    root = Path(artifacts_dir)
    (root / "live_reply.md").write_text("command output\n", encoding="utf-8")
    (root / "workflow_state.json").write_text(
        json.dumps({"workflow_name": "run", "status": "running", "steps": []}),
        encoding="utf-8",
    )
    members = [artifacts_dir]
    patch_project_records(monkeypatch, members)
    settlement = Settlement(
        artifacts_dir=artifacts_dir,
        project_file=project_file,
        monkeypatch=monkeypatch,
        members=members,
    )

    def resolve_plan(*_args: object, **_kwargs: object) -> AgentSessionAttachLaunchPlan:
        return AgentSessionAttachLaunchPlan(
            parent_arg="acme",
            suffix_arg="@",
            parent_name="acme--0",
            parent_base="acme",
            parent_timestamp=MONITOR_TIMESTAMP,
            parent_artifacts_dir=artifacts_dir,
            role_suffix="--1",
            agent_name=CHILD_NAME,
            agent_session_role="code",
            parent_agent_session_member_name="acme--0",
            parent_agent_session_role_suffix="--0",
            parent_needs_rename=False,
            parent_project_name="proj",
            parent_is_running=False,
            parent_cl_name="acme",
            parent_workspace_dir=str(workspace),
            parent_workspace_num=3,
        )

    def spawn(**kwargs: Any) -> AgentLaunchResult:
        settlement.spawns.append(kwargs)
        child_dir = ""
        if settlement.child_registers:
            child_dir = make_starter_agent(
                "proj", CHILD_TIMESTAMP, CHILD_NAME, agent_session="acme"
            )
            members.append(child_dir)
        return AgentLaunchResult(
            pid=DEAD_PID,
            workspace_num=3,
            workspace_dir=str(workspace),
            output_path=str(tmp_path / "child.txt"),
            artifacts_dir=child_dir,
            agent_name=CHILD_NAME,
        )

    monkeypatch.setattr(
        followup_module, "resolve_agent_session_attach_plan", resolve_plan
    )
    monkeypatch.setattr(followup_module, "spawn_agent_subprocess", spawn)
    return settlement


def _die_after_call(module: Any, name: str, *, call: int = 1) -> Callable[..., None]:
    """Die once *module*'s *name* has returned for the *call*-th time."""

    def inject(patch: pytest.MonkeyPatch) -> None:
        real = getattr(module, name)
        calls: list[None] = []

        def wrapper(*args: Any, **kwargs: Any) -> Any:
            result = real(*args, **kwargs)
            calls.append(None)
            if len(calls) == call:
                raise SupervisorDied(f"after {name} call {call}")
            return result

        patch.setattr(module, name, wrapper)

    return inject


def _die_at_delivery(point: str) -> Callable[..., None]:
    def inject(patch: pytest.MonkeyPatch) -> None:
        patch.setitem(os.environ, DELIVERY_CRASH_ENV, point)

    return inject


#: Every place a supervisor can die, named for the last write that landed.
BOUNDARIES: dict[str, Callable[..., None]] = {
    "nothing": _die_after_call(
        supervise_finish_module, "persist_monitor_result_best_effort"
    ),
    "final-state": _die_after_call(supervise_finish_module, "write_agent_meta_atomic"),
    "chat": _die_after_call(supervise_finish_module, "save_chat_history"),
    "delivery-reserved": _die_at_delivery("after_reserve"),
    "delivery-dispatching": _die_at_delivery("before_spawn"),
    "spawned": _die_at_delivery("after_spawn"),
    "receipt": _die_after_call(followup_module, "mark_receiver_spawned"),
    "agent-name": _die_after_call(followup_module, "_record_launched"),
    "outcome": _die_after_call(supervise_finish_module, "wait_for_followup_started"),
    "settled": _die_after_call(
        supervise_finish_module, "write_agent_meta_atomic", call=2
    ),
    "done": _die_after_call(
        supervise_finish_module, "write_done_marker_and_update_index"
    ),
}

__all__ = [
    "BOOT_TIME",
    "BOUNDARIES",
    "CHILD_NAME",
    "COMMAND_OUTCOMES",
    "CommandOutcome",
    "Settlement",
    "SupervisorDied",
    "make_settlement",
]
