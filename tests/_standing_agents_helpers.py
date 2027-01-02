"""The agents of a standing task's runs, as real turns with live processes."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from sase.axe import state
from sase.axe.chop_agents import (
    agent_meta_from_chop_env,
    record_chop_agent_launch_from_env,
)
from sase.axe.chop_lifecycle import finalize_launched_chop_runs
from sase.axe.standing_open_run import OpenRun, open_runs
from sase.axe.standing_settle import tend_open_runs
from sase.bead.model import Issue
from sase.core.process_identity import process_identity_token
from sase.core.time import get_timezone
from sase.notifications.models import Notification
from sase.notifications.store import load_notifications
from tests._axe_chop_proposal_launch_helpers import config
from tests._bead_cancel_helpers import PROJECT, read_json
from tests._bead_stop_helpers import age, update_meta, write_marker
from tests._standing_launch_helpers import ROUTINE, StandingWorld

JOB = "files"


@dataclass
class AgentWorld:
    """A standing job whose agents run until a test ends them."""

    standing: StandingWorld
    turns: dict[str, str] = field(default_factory=dict)
    """The newest turn of each agent."""

    _processes: list[subprocess.Popen[bytes]] = field(default_factory=list)

    # --- Agents --------------------------------------------------------------

    def start(self, name: str, env: dict[str, str]) -> dict[str, Any]:
        """Start an agent, as the launcher and its runner would record it."""
        meta = {
            **agent_meta_from_chop_env(env),
            "launch_bead_id": env.get("SASE_LAUNCH_BEAD_ID"),
        }
        stamp = self.turn(name, run_started_at="2026-12-28T12:00:00Z", **meta)
        pid = self._processes[-1].pid
        record_chop_agent_launch_from_env(
            pid=pid,
            project_file=f"/projects/{PROJECT}/{PROJECT}.sase",
            project_name=PROJECT,
            workspace_num=2,
            workflow_name=f"ace(run)-{stamp}",
            cl_name=PROJECT,
            timestamp=stamp,
            prompt=name,
            env=env,
        )
        return {"pid": pid, "timestamp": stamp, "artifacts_dir": self.turns[name]}

    def turn(self, name: str, **meta: Any) -> str:
        """Start one turn with a live process, and return its launch timestamp."""
        moment = datetime.now(get_timezone()) + timedelta(seconds=len(self._processes))
        stamp = moment.strftime("%Y%m%d%H%M%S")
        runs = Path(os.environ["SASE_HOME"], "projects", PROJECT, "artifacts/ace-run")
        turn = runs / stamp[:6] / stamp[6:8] / stamp
        write_marker(
            str(turn), "agent_meta.json", {"name": name, **meta, **self.process()}
        )
        self.turns[name] = str(turn)
        return moment.strftime("%y%m%d_%H%M%S")

    def process(self) -> dict[str, Any]:
        child = subprocess.Popen(["sleep", "300"])
        self._processes.append(child)
        return {
            "pid": child.pid,
            "process_identity": process_identity_token(child.pid),
        }

    def end(self, name: str, outcome: str = "completed", *commits: str) -> None:
        """Let the agent reply and then end with a result, some time ago."""
        turn = self.turns[name]
        Path(turn, "live_reply.md").write_text("I looked at it.")
        rows = [{"method": "create_commit", "commit_sha": sha} for sha in commits]
        write_marker(turn, "commit_results.json", rows)
        write_marker(turn, "done.json", {"outcome": outcome})
        self.vanish(name)

    def vanish(self, name: str) -> None:
        """Let the agent's process die without a word, some time ago."""
        turn = self.turns[name]
        pid = read_json(turn, "agent_meta.json")["pid"]
        for child in self._processes:
            if child.pid == pid:
                child.kill()
                child.wait()
        age(turn, 1)

    def queue(self, name: str, **waiting: Any) -> None:
        """Make the agent look as if it waited since it was launched."""
        update_meta(self.turns[name], run_started_at=None)
        write_marker(self.turns[name], "waiting.json", waiting)

    def close(self) -> None:
        for child in self._processes:
            child.kill()
            child.wait()

    # --- The scheduler -------------------------------------------------------

    def launch(self) -> Issue:
        """Run the job, and return the run that it recorded."""
        assert self.standing.tick().status == "launched"
        return self.run()

    def settle(self) -> None:
        """Do what every tick of the routine does for the runs of the job."""
        finalize_launched_chop_runs(ROUTINE, [JOB])
        tend_open_runs(
            ROUTINE,
            self.standing.chop,
            config(self.standing.tmp_path),
            context_file=str(self.standing.tmp_path / "context.json"),
            timeout=None,
        )

    def make_older(self, hours: int) -> None:
        """Move everything the scheduler knows of its open runs into the past."""
        [run] = self.open
        for name in ("started_at", "ended_at"):
            if moment := getattr(run, name):
                then = datetime.fromisoformat(moment) - timedelta(hours=hours)
                path = self._run_file(run)
                path.write_text(
                    json.dumps({**json.loads(path.read_text()), name: then.isoformat()})
                )

    def _run_file(self, run: OpenRun) -> Path:
        job_dir = state.chop_runs_dir(ROUTINE, JOB).parent
        return job_dir / "standing_runs" / f"{run.run_id}.json"

    @property
    def open(self) -> list[OpenRun]:
        return open_runs(ROUTINE, JOB)

    def run(self) -> Issue:
        """Return the newest run in the bead store."""
        [task] = [
            bead
            for bead in self.standing.cancel.store.list_issues()
            if bead.task_type == "standing"
        ]
        return self.standing.runs(task)[0]

    def log(self, run_id: str) -> str:
        return state.read_chop_run_log_tail(ROUTINE, JOB, run_id)


def notices() -> list[Notification]:
    """Return what a person was told about standing tasks, oldest first."""
    return [
        row
        for row in load_notifications(include_dismissed=True)
        if (row.dedup_key or "").startswith("standing:")
    ]


@pytest.fixture(name="agents")
def agent_world(standing: StandingWorld) -> Iterator[AgentWorld]:
    world = AgentWorld(standing)
    standing.start_agent = world.start
    yield world
    world.close()
