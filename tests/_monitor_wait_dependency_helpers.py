"""Shared helpers for monitor wait-dependency tests.

Public aliases (``agent_session_fork_source``, ``identity_dep``,
``monitor_handoff_agent_session``, ``update_meta``,
``write_completed_workflow_state``, ``write_monitor_done``) let split test
modules share these builders without importing ``_``-prefixed names across
files.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from sase.core.process_identity import identity_boot_id
from sase.monitor.delivery import DELIVERY_DIRNAME, delivery_record_filename
from sase.monitor.delivery_receipts import (
    RECEIVER_RECEIPT_DIRNAME,
    RECEIVER_RECEIPT_SCHEMA_VERSION,
)
from sase.monitor.identity import process_identity
from tests._agent_names_fixtures import make_agent


def _identity_dep(artifact_dir: Path, *, name: str) -> dict[str, str]:
    return {
        "project_name": "proj",
        "timestamp": artifact_dir.name,
        "artifact_dir": str(artifact_dir),
        "name": name,
    }


def _agent_session_fork_source(root_dir: Path, *, name: str) -> dict[str, str]:
    return {**_identity_dep(root_dir, name=name), "kind": "session"}


def _monitor_member(
    tmp_path: Path,
    monitor_state: object,
    *,
    with_done_marker: bool = True,
) -> Path:
    artifact_dir = make_agent(
        tmp_path,
        "proj",
        "20260813090000",
        "monitor-lane--mon",
        workflow_name="monitor-lane",
        agent_session="monitor-lane",
        role_suffix="--mon",
    )
    meta_path = artifact_dir / "agent_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta.update(
        {
            "agent_clan": "monitor-clan",
            "agent_clan_generation": "20260813085900",
            "monitor_state": "running",
        }
    )
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    if with_done_marker:
        done: dict[str, object] = {"outcome": "monitored"}
        if monitor_state is not None:
            done["monitor_state"] = monitor_state
        (artifact_dir / "done.json").write_text(
            json.dumps(done),
            encoding="utf-8",
        )
    return artifact_dir


def _update_meta(artifact_dir: Path, **updates: object) -> None:
    meta_path = artifact_dir / "agent_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta.update(updates)
    meta_path.write_text(json.dumps(meta), encoding="utf-8")


def _write_monitor_done(
    artifact_dir: Path,
    *,
    monitor_state: str = "timeout",
    followup_outcome: str | None = "launched",
    followup_agent: str | None = "monitor-lane--1",
) -> None:
    done: dict[str, object] = {
        "outcome": "monitored",
        "monitor_state": monitor_state,
    }
    if followup_outcome is not None:
        done["monitor_followup_outcome"] = followup_outcome
    if followup_agent is not None:
        done["monitor_followup_agent"] = followup_agent
    (artifact_dir / "done.json").write_text(json.dumps(done), encoding="utf-8")


def _write_completed_workflow_state(artifact_dir: Path) -> None:
    (artifact_dir / "workflow_state.json").write_text(
        json.dumps(
            {
                "workflow_name": "monitor-lane",
                "status": "completed",
                "current_step_index": 0,
                "steps": [
                    {
                        "name": "main",
                        "status": "completed",
                        "error": None,
                        "traceback": None,
                    }
                ],
                "appears_as_agent": True,
            }
        ),
        encoding="utf-8",
    )
    (artifact_dir / "prompt_step_main.json").write_text(
        json.dumps(
            {
                "step_name": "main",
                "status": "completed",
                "error": None,
                "traceback": None,
            }
        ),
        encoding="utf-8",
    )


def _monitor_handoff_agent_session(
    tmp_path: Path,
    *,
    monitor_state: str = "timeout",
    followup_outcome: str | None = "launched",
    followup_agent: str | None = "monitor-lane--1",
    successor_outcome: str | None | bool = "completed",
) -> tuple[Path, Path, Path | None]:
    root_dir = make_agent(
        tmp_path,
        "proj",
        "20260813085800",
        "monitor-lane--plan",
        workflow_name="monitor-lane",
        agent_session="monitor-lane",
        role_suffix="--plan",
        done=True,
        outcome="completed",
    )
    monitor_dir = make_agent(
        tmp_path,
        "proj",
        "20260813090000",
        "monitor-lane--mon",
        workflow_name="monitor-lane",
        agent_session="monitor-lane",
        role_suffix="--mon",
        parent_timestamp=root_dir.name,
    )
    _update_meta(
        monitor_dir,
        monitor_state=monitor_state,
        monitor_followup_outcome=followup_outcome,
        monitor_followup_agent=followup_agent,
    )
    _write_monitor_done(
        monitor_dir,
        monitor_state=monitor_state,
        followup_outcome=followup_outcome,
        followup_agent=None,
    )

    successor_dir: Path | None = None
    if successor_outcome is not None:
        successor_dir = make_agent(
            tmp_path,
            "proj",
            "20260813090100",
            followup_agent or "monitor-lane--1",
            workflow_name="monitor-lane",
            agent_session="monitor-lane",
            role_suffix="--1",
            parent_timestamp=root_dir.name,
            done=isinstance(successor_outcome, str),
            outcome=successor_outcome if isinstance(successor_outcome, str) else None,
        )
    return root_dir, monitor_dir, successor_dir


def monitor_handoff_agent_session(
    tmp_path: Path,
    *,
    monitor_state: str = "timeout",
    followup_outcome: str | None = "launched",
    followup_agent: str | None = "monitor-lane--1",
    successor_outcome: str | None | bool = "completed",
) -> tuple[Path, Path, Path | None]:
    """Public alias for split test modules (see module docstring)."""
    return _monitor_handoff_agent_session(
        tmp_path,
        monitor_state=monitor_state,
        followup_outcome=followup_outcome,
        followup_agent=followup_agent,
        successor_outcome=successor_outcome,
    )


def write_completed_workflow_state(artifact_dir: Path) -> None:
    """Public alias for split test modules (see module docstring)."""
    _write_completed_workflow_state(artifact_dir)


# Public aliases for split test modules (see module docstring).
agent_session_fork_source = _agent_session_fork_source
identity_dep = _identity_dep
update_meta = _update_meta
write_monitor_done = _write_monitor_done


def write_receiver_launch_receipt(
    artifacts_dir: Path,
    *,
    identity: str,
    pid: int,
    process_identity: str | None = None,
    receiver_artifacts_dir: str | None = None,
    monitor_id: str = "mon-1",
    result_id: str = "res-1",
    branch: str = "failed",
    schema_version: int = RECEIVER_RECEIPT_SCHEMA_VERSION,
    filename: str | None = None,
    payload: Any | None = None,
) -> Path:
    """Write one receiver launch receipt under *artifacts_dir*."""
    key = {
        "monitor_id": monitor_id,
        "result_id": result_id,
        "branch": branch,
    }
    directory = (
        Path(artifacts_dir)
        / "continuation"
        / DELIVERY_DIRNAME
        / RECEIVER_RECEIPT_DIRNAME
    )
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (filename or delivery_record_filename(key))
    if payload is None:
        payload = {
            "schema_version": schema_version,
            "key": key,
            "identity": identity,
            "pid": pid,
            "process_identity": process_identity,
            "receiver_artifacts_dir": receiver_artifacts_dir,
            "recorded_at": "2026-12-18T00:00:00Z",
        }
    if isinstance(payload, (dict, list)):
        path.write_text(json.dumps(payload), encoding="utf-8")
    else:
        path.write_text(str(payload), encoding="utf-8")
    return path


def live_receiver_process() -> tuple[int, str]:
    """Return this process's pid and a verifiable identity token.

    Skips the calling test when the host cannot prove boot-id identity.
    """

    pid = os.getpid()
    token = process_identity(pid)
    if identity_boot_id(token) is None:
        pytest.skip("no verifiable process identity on this host")
    return pid, token


def assign_clan(
    *artifact_dirs: Path, generation: str, clan: str = "monitor-lane"
) -> None:
    """Stamp every member with the same clan generation used by wait tests."""

    for artifact_dir in artifact_dirs:
        _update_meta(
            artifact_dir,
            agent_clan=clan,
            agent_clan_generation=generation,
        )
