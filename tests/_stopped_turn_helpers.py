"""Marker fixtures for turns that SASE stopped, and every way to load them."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from sase.ace.tui.models import agent_loader
from sase.ace.tui.models.agent import Agent
from sase.core.agent_scan_facade import (
    default_agent_artifact_index_path,
    rebuild_agent_artifact_index,
)

REASON = "Bead sase-1.2 was canceled"
CANCELED_DONE: dict[str, Any] = {
    "outcome": "stopped",
    "status_label": "CANCELED",
    "status_bucket": "Done",
    "stop_reason": REASON,
}
KILL_ERROR = "Agent was killed by SIGTERM"
KILL_TRACEBACK = "Traceback (most recent call last): SIGTERM"

ROOT = "20261201000000"
SECOND = "20261201000100"
THIRD = "20261201000200"


def canceled_turn_done(kind: str, **overrides: Any) -> dict[str, Any]:
    """Return the done marker of a canceled monitor or gate."""
    return {
        "outcome": "monitored" if kind == "monitor" else "gated",
        "status_label": "CANCELED",
        "stop_reason": REASON,
        f"{kind}_id": f"{kind}-1",
        f"{kind}_state": "stopped",
        **overrides,
    }


def write_turn(
    projects: Path,
    timestamp: str,
    *,
    name: str,
    done: dict[str, Any] | None,
    role: str = "root",
    session: str | None = None,
    parent: str | None = None,
    workflow: str | None = None,
    step: str | None = None,
    meta: dict[str, Any] | None = None,
    project: str = "demo",
) -> Path:
    """Write one turn. *workflow* and *step* are raw marker statuses."""
    project_dir = projects / project
    directory = project_dir / "artifacts" / "ace-run" / timestamp
    directory.mkdir(parents=True)
    project_file = project_dir / f"{project}.sase"
    if not project_file.exists():
        project_file.write_text(f"PROJECT_NAME: {project}\n")
    failure = {"error": KILL_ERROR, "traceback": KILL_TRACEBACK}

    def write(file_name: str, payload: dict[str, Any]) -> None:
        (directory / file_name).write_text(json.dumps(payload), encoding="utf-8")

    identity: dict[str, Any] = {
        "name": name,
        "cl_name": "demo",
        "changespec_name": "demo",
        # Local time, like the directory name, so a later turn starts later.
        "run_started_at": datetime.strptime(timestamp, "%Y%m%d%H%M%S")
        .astimezone()
        .isoformat(),
    }
    if session is not None:
        identity |= {"agent_session": session, "agent_session_role": role}
    if parent is not None:
        identity["parent_timestamp"] = parent
    write("agent_meta.json", identity | (meta or {}))
    if workflow is not None:
        write(
            "workflow_state.json",
            {
                "workflow_name": "ace-run",
                "status": workflow,
                "current_step_index": 0,
                "steps": [],
                "context": {"cl_name": "demo"},
                "appears_as_agent": True,
                **(failure if workflow == "failed" else {}),
            },
        )
    if step is not None:
        write(
            "prompt_step_main.json",
            {
                "workflow_name": "ace-run",
                "step_name": "main",
                "step_type": "agent",
                "step_index": 0,
                "total_steps": 1,
                "status": step,
                "artifacts_dir": str(directory),
                **(failure if step == "failed" else {}),
            },
        )
    if done is not None:
        write("done.json", {"cl_name": "demo", "name": name} | done)
    return directory


def turn_dirs(projects: Path) -> list[Path]:
    return sorted(path.parent for path in projects.rglob("agent_meta.json"))


def _load_full(projects: Path) -> list[Agent]:
    return agent_loader.load_all_agents(patch_snapshot=[])


def _build_index(projects: Path) -> None:
    """Build the index that selecting a compact row reads its record from."""
    index_path = default_agent_artifact_index_path(projects.parent)
    rebuild_agent_artifact_index(index_path, projects)


def _load_index(projects: Path) -> list[Agent]:
    _build_index(projects)
    agents, state = agent_loader.load_tiered_agents(patch_snapshot=[])
    assert state.used_artifact_index
    return agents


def _load_source_scan(projects: Path) -> list[Agent]:
    _build_index(projects)
    agents, state = agent_loader.load_tiered_agents(
        patch_snapshot=[], use_artifact_index=False
    )
    assert not state.used_artifact_index
    return agents


def _load_delta(projects: Path) -> list[Agent]:
    _build_index(projects)
    agents, _state = agent_loader.load_artifact_delta_agents(
        turn_dirs(projects), patch_snapshot=[], update_index=False
    )
    return agents


#: Full records, compact records from the index, compact records from a source
#: scan, and the exact directories of a file-watcher delta.
LOADERS: dict[str, Callable[[Path], list[Agent]]] = {
    "full": _load_full,
    "index": _load_index,
    "scan": _load_source_scan,
    "delta": _load_delta,
}


def turn_row(agents: list[Agent], timestamp: str, project: str = "demo") -> Agent:
    """Return the one row of a turn, not its workflow steps."""
    [row] = [
        agent
        for agent in agents
        if agent.raw_suffix == timestamp
        and not agent.is_workflow_step_child
        and agent.project_file.endswith(f"/{project}.sase")
    ]
    return row


def main_step(agents: list[Agent], timestamp: str, project: str = "demo") -> Agent:
    """Return a turn's own ``main`` step.

    Step rows join a parent by timestamp alone, so two projects that share one
    list each step twice.
    """
    steps = {
        id(agent): agent
        for agent in agents
        if agent.is_workflow_step_child
        and agent.parent_timestamp == timestamp
        and agent.step_name == "main"
        and agent.project_file.endswith(f"/{project}.sase")
    }
    [step] = steps.values()
    return step
