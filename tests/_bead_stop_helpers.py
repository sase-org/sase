"""Turns, processes and claims for the bead stop tests."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from sase.core.agent_scan_facade import (
    default_agent_artifact_index_path,
    rebuild_agent_artifact_index,
)
from sase.core.paths import sase_projects_dir
from sase.core.process_identity import process_identity_token
from sase.running_field import WorkspaceClaim
from tests._bead_cancel_helpers import PROJECT, CancelWorld

LiveProcess = Callable[[], dict[str, Any]]

RUNNING = {
    "run_started_at": "2026-12-23T12:00:00Z",
    "lifecycle_phase": "provider_running",
}


@pytest.fixture(name="process")
def live_process() -> Iterator[LiveProcess]:
    """Return a factory for real processes, as the metadata a turn records."""
    started: list[subprocess.Popen[bytes]] = []

    def start() -> dict[str, Any]:
        child = subprocess.Popen(["sleep", "300"])
        started.append(child)
        return {
            "pid": child.pid,
            "process_identity": process_identity_token(child.pid),
        }

    yield start
    for child in started:
        child.kill()
        child.wait()


def write_marker(turn: str, name: str, payload: object) -> None:
    path = Path(turn) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def update_meta(turn: str, **fields: Any) -> None:
    path = Path(turn) / "agent_meta.json"
    meta = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**meta, **fields}), encoding="utf-8")


def finish(turn: str, outcome: str = "completed", **fields: Any) -> str:
    write_marker(turn, "done.json", {"outcome": outcome, **fields})
    return turn


def age(turn: str, days: int) -> None:
    """Make *turn* look as if nothing touched it for *days*."""
    for path in Path(turn).iterdir():
        moment = path.stat().st_mtime - days * 86_400
        os.utime(path, (moment, moment))


def index_turns() -> None:
    rebuild_agent_artifact_index(
        default_agent_artifact_index_path(), sase_projects_dir()
    )


def claim(turn: str, workspace: int, pid: int, *, pinned: bool = False) -> None:
    """Give *turn* a claim on *workspace* in its project file."""
    path = sase_projects_dir() / PROJECT / f"{PROJECT}.sase"
    line = WorkspaceClaim(
        workspace_num=workspace,
        workflow="ace(run)",
        cl_name=PROJECT,
        pid=pid,
        artifacts_timestamp=Path(turn).name,
        pinned=pinned,
    ).to_line()
    old = path.read_text(encoding="utf-8") if path.exists() else "RUNNING:\n"
    path.write_text(f"{old}{line}\n", encoding="utf-8")


def gate_turn(world: CancelWorld, bead_id: str, state: str, **meta: Any) -> str:
    return world.turn(
        bead_id,
        agent_session="s",
        agent_session_role="gate",
        turn_kind="gate",
        gate_id="gate-1",
        gate_kind="epic_plan",
        gate_state=state,
        **meta,
    )


def monitor_turn(world: CancelWorld, bead_id: str, state: str, **meta: Any) -> str:
    return world.turn(
        bead_id,
        agent_session="s",
        agent_session_role="monitor",
        turn_kind="monitor",
        monitor_id="monitor-1",
        monitor_command="just check",
        monitor_state=state,
        monitor_settled=state not in {"staged", "running"},
        **meta,
    )
