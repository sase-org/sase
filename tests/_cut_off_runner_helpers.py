"""Real runner processes for the tests about runs that were cut off.

The child runs the real ``run_agent_runner.main()``. Only what needs a model or
a project checkout is replaced: the bootstrap, the way to the execution loop,
and the workflow itself.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sase.axe.run_agent_lean_wait as lean_wait_module
from sase.agent._user_kill_intent import write_user_kill_intent
from sase.core.process_identity import process_identity_token
from sase.env_contracts import SASE_RUNNER_LEAN_WAIT_SPEC_ENV
from sase.running_field import WorkspaceClaim, get_claimed_workspaces

PROJECT = "proj"
#: One launch, as its artifacts directory and as its command line name it.
TIMESTAMP = "20261226120000"
LAUNCH_TIMESTAMP = "261226_120000"
WORKSPACE = 12
EPIC = "proj-7"

RUNNER = r"""
import json, os, sys, time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sase.agent import scope_sweep
from sase.axe import (
    _run_agent_runner_admission,
    run_agent_runner,
    run_agent_wait_slots,
)
from sase.axe.run_agent_exec import run_execution_loop
from sase.axe.run_agent_exec_types import AgentExecContext
from sase.axe.run_agent_runner_signals import install_workspace_release_sigterm_handler
from sase.axe.runner_signals import was_killed

mode, ready = os.environ["CUT_OFF_MODE"], Path(os.environ["CUT_OFF_READY"])


def block():
    ready.touch()
    deadline = time.monotonic() + 60
    while not was_killed() and time.monotonic() < deadline:
        time.sleep(0.01)


def bootstrap(state):
    install_workspace_release_sigterm_handler(
        project_file=state.project_file,
        workspace_num=state.workspace_num,
        workflow_name=state.workflow_name,
        cl_name=state.cl_name,
        is_home_mode=state.is_home_mode,
        workspace_dir=state.workspace_dir,
        artifacts_dir_getter=lambda: state.signal_fallback_artifacts_dir,
    )
    meta = json.loads((Path(state.artifacts_dir) / "agent_meta.json").read_text())
    state.agent_name = meta["name"]
    waits = mode == "wait"
    info = SimpleNamespace(
        wait_names=["nobody"] if waits else [], wait_identity_deps=[],
        wait_fork_sources=[], wait_beads=[], wait_hoods=[], wait_duration=None,
        wait_until=None, wait_for_epics_of=None, wait_runners=None,
        queue_capacity_multiplier=None, wait_priority=None, queue_weight=1.0,
        queue_weight_explicit=False, local_macros=None, hold=None,
    )
    if waits:
        ready.touch()
    return SimpleNamespace(
        info=info, agent_meta=meta, has_dependency_wait=waits, has_wait=waits,
        inherited_commit_finalizer_baseline=False,
    )


def queue(*, artifacts_dir, **_kwargs):
    Path(artifacts_dir, "waiting.json").write_text(json.dumps({"waiting_for": []}))
    ready.touch()
    return None, False


def launch(state, bootstrap):
    result = run_execution_loop(
        AgentExecContext(
            cl_name=state.cl_name, project_file=state.project_file,
            workspace_dir=state.workspace_dir, output_path=state.output_path,
            workspace_num=state.workspace_num, timestamp=state.timestamp,
            workflow_name=state.workflow_name, update_target="",
            project_name=state.project_name, is_home_mode=False,
            artifacts_dir=state.artifacts_dir,
            artifacts_timestamp=state.artifacts_timestamp, vcs_tag=None,
            agent_name=state.agent_name, agent_model=None, agent_llm_provider=None,
            agent_vcs_provider=None, agent_hidden=False,
            agent_meta=bootstrap.agent_meta, local_macros=None,
        ),
        state.prompt,
    )
    state.exec_outcome, state.success = result.outcome, result.success
    state.suppress_completion_notification = True
    if mode == "finished":
        block()


def workflow(*_args, **_kwargs):
    if mode == "work":
        block()
        raise RuntimeError("the provider got the signal too")
    return SimpleNamespace(response_text="all done", continuation_prepared_ref=None)


slots = (
    patch.object(run_agent_wait_slots, "_try_claim_runner_slot", side_effect=queue)
    if mode == "queue"
    else patch.object(_run_agent_runner_admission, "wait_for_runner_slot", return_value="now")
)
with (
    slots,
    patch.object(run_agent_runner, "_defer_start_across_code_swap"),
    patch.object(run_agent_runner, "bootstrap_agent_run", side_effect=bootstrap),
    patch.object(
        _run_agent_runner_admission, "expand_deferred_launch_macros", side_effect=lambda p, *a, **k: p
    ),
    patch.object(_run_agent_runner_admission, "launch_agent_run", side_effect=launch),
    patch.object(scope_sweep, "sweep_own_agent_scope"),
    patch("sase.macro.workflow_runner.execute_workflow", side_effect=workflow),
    patch(
        "sase.bead.claims.release_bead_claim_for_agent",
        side_effect=lambda **_kw: Path(os.environ["CUT_OFF_BEAD"]).touch(),
    ),
):
    run_agent_runner.main()
"""


def _wait_until(condition: Any, what: str, timeout: float = 45.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.02)  # sase-test-wait: polls a real runner process


@dataclass
class CutOffRunner:
    """One real runner, its records, and its workspace claim."""

    root: Path
    process: subprocess.Popen[bytes] | None = None
    output: Path = field(init=False)

    def __post_init__(self) -> None:
        self.output = self.root / "output.log"

    @property
    def home(self) -> Path:
        return self.root / ".sase"

    @property
    def project_file(self) -> str:
        return str(self.home / "projects" / PROJECT / f"{PROJECT}.sase")

    @property
    def artifacts(self) -> Path:
        from sase.artifacts import launch_artifacts_dir

        return Path(launch_artifacts_dir(PROJECT, LAUNCH_TIMESTAMP))

    def meta(self) -> dict[str, Any]:
        return json.loads((self.artifacts / "agent_meta.json").read_text())

    def done(self) -> dict[str, Any] | None:
        path = self.artifacts / "done.json"
        return json.loads(path.read_text()) if path.exists() else None

    def has(self, name: str) -> bool:
        return (self.artifacts / name).exists()

    def claims(self) -> list[WorkspaceClaim]:
        return get_claimed_workspaces(self.project_file)

    def bead_was_released(self) -> bool:
        return (self.root / "bead_released").exists()

    def start(self, mode: str, *, lean: bool = False) -> None:
        """Start a runner in *mode* and return once it is there."""
        self.artifacts.mkdir(parents=True, exist_ok=True)
        script = self.root / "runner.py"
        script.write_text(RUNNER, encoding="utf-8")
        checkout = self.root / "checkout"
        checkout.mkdir(exist_ok=True)
        prompt = self.root / "prompt.md"
        prompt.write_text("Do the work", encoding="utf-8")
        argv = [
            sys.executable, str(script), PROJECT, self.project_file, str(checkout),
            str(self.output), str(WORKSPACE), f"ace(run)-{TIMESTAMP}", str(prompt),
            LAUNCH_TIMESTAMP, "", PROJECT, PROJECT, "0",
        ]  # fmt: skip
        env = {
            **os.environ,
            "SASE_HOME": str(self.home),
            "CUT_OFF_MODE": mode,
            "CUT_OFF_READY": str(self.root / "ready"),
            "CUT_OFF_BEAD": str(self.root / "bead_released"),
        }
        for name in ("SASE_ARTIFACTS_DIR", "SASE_AGENT_AUTO_DISMISS"):
            env.pop(name, None)
        if lean:
            now = time.time()
            env[SASE_RUNNER_LEAN_WAIT_SPEC_ENV] = json.dumps(
                {
                    "version": 1,
                    "artifacts_dir": str(self.artifacts),
                    "project_name": None,
                    "runner_argv": argv,
                    "mode": "dependency",
                    "deadline_epoch": None,
                    "heartbeat_path": None,
                    "bead_sync_hint": False,
                    "bead_sync_role": "",
                    "blocked_since": now - 30,
                    "handed_off_at": now,
                }
            )
            argv = [sys.executable, str(lean_wait_module.__file__), TIMESTAMP]
        gate_in, gate_out = os.pipe()
        # The records have to be there before the runner reads them.
        launcher = "import os, sys; os.read(0, 1); os.execv(sys.argv[1], sys.argv[1:])"
        with self.output.open("ab") as output:
            self.process = subprocess.Popen(
                [sys.executable, "-c", launcher, *argv],
                stdin=gate_in,
                stdout=output,
                stderr=output,
                env=env,
                start_new_session=True,
            )
        os.close(gate_in)
        self._write_records(mode, lean=lean)
        os.write(gate_out, b"x")
        os.close(gate_out)
        if lean:
            _wait_until(lambda: "Parked in lean waiter" in self.text(), "lean waiter")
        else:
            _wait_until((self.root / "ready").exists, f"runner:\n{self.text()}")
            if mode in {"wait", "queue"}:
                _wait_until(lambda: self.has("waiting.json"), "waiting.json")

    def _write_records(self, mode: str, *, lean: bool) -> None:
        assert self.process is not None
        pid = self.process.pid
        meta = {
            "name": f"{EPIC}.1",
            "pid": pid,
            # ``exec`` keeps the process, so this stays its identity.
            "process_identity": process_identity_token(pid),
            "cl_name": PROJECT,
            "workspace_num": WORKSPACE,
            "output_path": str(self.output),
            "agent_clan": EPIC,
            "clan_tribe": "epic",
        }
        if mode in {"work", "finished"}:
            meta["run_started_at"] = "2026-12-26T17:00:00+00:00"
        self._write("agent_meta.json", meta)
        self._write(
            "bead_claim.json",
            {
                "bead_id": f"{EPIC}.1",
                "agent_name": f"{EPIC}.1",
                "project_name": PROJECT,
            },
        )
        (self.artifacts / "submitted_prompt.md").write_text("Do the work")
        if lean:
            self._write("waiting.json", {"waiting_for": ["nobody"]})
        claim = WorkspaceClaim(
            WORKSPACE, f"ace(run)-{TIMESTAMP}", PROJECT, pid, TIMESTAMP
        )
        Path(self.project_file).write_text(
            f"NAME: {PROJECT}\n\nRUNNING:\n{claim.to_line()}\n", encoding="utf-8"
        )

    def _write(self, name: str, payload: dict[str, Any]) -> None:
        (self.artifacts / name).write_text(json.dumps(payload), encoding="utf-8")

    def ask_for_stop(self) -> None:
        assert self.process is not None
        assert write_user_kill_intent(
            self.artifacts, pid=self.process.pid, source="test"
        )

    def send(self, signum: int = signal.SIGTERM) -> None:
        """Signal the runner and wait until it is gone."""
        assert self.process is not None
        os.kill(self.process.pid, signum)
        self.process.wait(timeout=45)

    def text(self) -> str:
        if not self.output.exists():
            return ""
        return self.output.read_text(encoding="utf-8", errors="replace")

    def cleanup(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.kill()
            self.process.wait()
