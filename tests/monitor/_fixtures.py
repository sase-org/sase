"""Shared fixtures for ``sase.monitor`` tests.

Builds real ``agent_meta.json`` / ``done.json`` files under a sandboxed
``SASE_HOME`` and a real ``.sase`` project file for workspace claims, then
reads scan-shaped records straight off disk -- bypassing the Rust-backed
artifact index/scanner so these tests do not depend on a compiled binding.

Also carries the bounded-wait helpers the monitor tests use to poll for
markers written by real supervisor subprocesses.
"""

from __future__ import annotations

from collections.abc import Mapping
import json
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest

from sase.core.agent_scan_wire import AgentMetaWire, DoneMarkerWire
from sase.core.agent_scan_wire_agent_session_turn import (
    agent_session_turn_from_mapping,
)
from sase.core.agent_scan_wire_records import AgentArtifactRecordWire
from sase.core.paths import sase_projects_dir
from sase.core.wire import known_field_kwargs, with_agent_session_keys
from sase.procs import kill_proc
from sase.running_field import WorkspaceClaim
from tests._conftest_environment import TOOL_RUN_RECORDING_ENV_VARS

DEAD_PID = 99_999_999
POLL_TIMEOUT = 60.0
POLL_INTERVAL = 0.1


def without_tool_run_recording(env: Mapping[str, str]) -> dict[str, str]:
    """*env* minus the variables that make ``tools/run_silent`` record into an
    enclosing ToolRun or monitor.

    A fixture that runs ``tools/run_silent`` with an intentionally failing stage
    must not build its child environment from ``os.environ`` without this, or
    the fixture's stage leaks into the real run that launched the suite.
    """
    return {k: v for k, v in env.items() if k not in TOOL_RUN_RECORDING_ENV_VARS}


def isolate_from_enclosing_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """Drop the enclosing run's recording variables from this process's env."""
    for name in TOOL_RUN_RECORDING_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def make_starter_agent(
    project: str,
    timestamp: str,
    name: str,
    **meta_overrides: object,
) -> str:
    """Create a real sharded artifacts dir for a fake single (non-agent-session) agent."""
    artifact_dir = (
        sase_projects_dir()
        / project
        / "artifacts"
        / "ace-run"
        / timestamp[:6]
        / timestamp[6:8]
        / timestamp
    )
    artifact_dir.mkdir(parents=True)
    meta: dict[str, object] = {"name": name, "model": "test", **meta_overrides}
    (artifact_dir / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return str(artifact_dir)


def write_project_file(
    project: str,
    *,
    workspace_dir: str | None = None,
    running_claims: list[WorkspaceClaim] | None = None,
) -> str:
    """Write a real ``.sase`` project file with an optional RUNNING field."""
    project_dir = sase_projects_dir() / project
    project_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=project_dir, mode="w", delete=False, suffix=".sase", prefix=f"{project}."
    ) as f:
        f.write("# Test Project\n\n")
        if workspace_dir:
            f.write(f"WORKSPACE_DIR: {workspace_dir}\n")
        if running_claims:
            f.write("RUNNING:\n")
            for claim in running_claims:
                f.write(claim.to_line() + "\n")
        f.write("NAME: Test Feature\nDESCRIPTION:\n  Test\nPARENT: None\nPR: None\n")
        f.write("STATUS: Ready\n")
        path = f.name
    canonical = project_dir / f"{project}.gp"
    Path(path).replace(canonical)
    return str(canonical)


def register_workspace_checkout(primary_dir: str | Path, workspace_num: int) -> str:
    """Record a managed checkout in the workspace registry and return its path."""
    from sase.workspace_provider.registry import record_workspace
    from sase.workspace_provider.store import WorkspaceStore

    store = WorkspaceStore(str(primary_dir))
    workspace = store.resolve(workspace_num)
    checkout = Path(workspace.checkout_dir.rstrip("/"))
    checkout.mkdir(parents=True, exist_ok=True)
    record_workspace(store, workspace)
    return str(checkout)


def record_from_disk(artifacts_dir: str | Path) -> AgentArtifactRecordWire:
    """Read one real artifacts dir back into a scan-shaped record."""
    path = Path(artifacts_dir).resolve()
    relative = path.relative_to(sase_projects_dir().resolve())
    project_name = relative.parts[0]
    project_dir = sase_projects_dir() / project_name

    meta = _load(path / "agent_meta.json", AgentMetaWire)
    done_path = path / "done.json"
    done = _load(done_path, DoneMarkerWire) if done_path.exists() else None
    return AgentArtifactRecordWire(
        project_name=project_name,
        project_dir=str(project_dir),
        project_file=str(project_dir / f"{project_name}.gp"),
        workflow_dir_name="ace-run",
        artifact_dir=str(path),
        timestamp=path.name,
        agent_meta=meta,
        done=done,
        has_done_marker=done_path.exists(),
    )


def patch_project_records(
    monkeypatch: pytest.MonkeyPatch,
    artifacts_dirs: list[str],
) -> None:
    """Make ``sase.monitor.store`` see exactly *artifacts_dirs*, read live from disk."""
    from sase.monitor import store as store_module

    def fake(
        project_name: str | None,
        *,
        only_monitors: bool = False,
        agent_session: str | None = None,
    ) -> list[AgentArtifactRecordWire]:
        del only_monitors, agent_session
        return [
            record
            for record in (record_from_disk(d) for d in artifacts_dirs)
            if project_name is None or record.project_name == project_name
        ]

    monkeypatch.setattr(store_module, "project_records", fake)


def stop_and_wait(record: Any) -> dict[str, object]:
    """Stop a monitor the way a person does, and return its ``done.json``."""
    kill_proc(record.monitor_id)
    return wait_for_done(record.artifacts_dir)


def wait_for_done(
    artifacts_dir: str,
    *,
    timeout: float = POLL_TIMEOUT,
) -> dict[str, object]:
    """Block until a monitor member writes ``done.json`` and return it."""
    done_path = Path(artifacts_dir) / "done.json"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if done_path.exists():
            try:
                return json.loads(done_path.read_text())
            except json.JSONDecodeError:
                pass
        time.sleep(POLL_INTERVAL)
    raise AssertionError(f"monitor at {artifacts_dir} never finished")


def wait_for_path(path: Path, *, timeout: float = POLL_TIMEOUT) -> None:
    """Block until *path* exists."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(POLL_INTERVAL)  # sase-test-wait: poll subprocess file marker
    raise AssertionError(f"{path} was not created")


def _load[WireT](path: Path, cls: type[WireT]) -> WireT:
    data = with_agent_session_keys(json.loads(path.read_text(encoding="utf-8")))
    kwargs = known_field_kwargs(cls, data)
    if cls in (AgentMetaWire, DoneMarkerWire):
        kwargs["agent_session_turn"] = agent_session_turn_from_mapping(data)
    return cls(**kwargs)
