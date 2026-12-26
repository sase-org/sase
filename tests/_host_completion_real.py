"""Helpers for real-binding host-completion tests."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sase.agent import _host_completion_history, host_completion
from sase.agent.host_completion import HostCompletion
from tests._host_completion_fakes import patch_projects_root


def bind_named_session(
    monkeypatch: Any,
    tmp_path: Path,
    projects_dir: Path,
    root_dir: Path,
    *,
    name: str = "worker",
) -> None:
    """Point lookup at a disposable project and a fresh artifact index."""
    patch_projects_root(monkeypatch, projects_dir)
    monkeypatch.setattr(
        _host_completion_history,
        "default_agent_artifact_index_path",
        lambda *_a, **_k: tmp_path / "agent_artifact_index.sqlite",
    )
    monkeypatch.setattr(
        host_completion,
        "find_named_agent",
        lambda *_a, **_k: SimpleNamespace(name=name, artifacts_dir=str(root_dir)),
    )


def reset_index(tmp_path: Path) -> None:
    """Drop the disposable sqlite index so the next lookup rescans disk."""
    path = tmp_path / "agent_artifact_index.sqlite"
    path.unlink(missing_ok=True)
    for suffix in ("-wal", "-shm"):
        path.with_name(path.name + suffix).unlink(missing_ok=True)


def write_project(
    projects_dir: Path, claims: list[tuple[int, int, str]] | None = None
) -> None:
    project_file = projects_dir / "demo" / "demo.sase"
    project_file.parent.mkdir(parents=True, exist_ok=True)
    lines = ["RUNNING:"]
    for workspace_num, pid, timestamp in claims or []:
        lines.append(f"  #{workspace_num} | {pid} | run | demo | {timestamp}")
    project_file.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_turn(
    projects_dir: Path,
    *,
    timestamp: str,
    name: str,
    pid: int | None = None,
    workspace_num: int = 7,
    agent_session: str | None = None,
    parent_timestamp: str | None = None,
    stopped_at: str | None = None,
    extra_meta: dict[str, Any] | None = None,
    done: dict[str, Any] | None = None,
    waiting: dict[str, Any] | None = None,
    pending_question: dict[str, Any] | None = None,
) -> Path:
    artifact_dir = projects_dir / "demo" / "artifacts" / "ace-run" / timestamp
    artifact_dir.mkdir(parents=True, exist_ok=True)
    meta: dict[str, Any] = {"name": name, "workspace_num": workspace_num}
    if pid is not None:
        meta["pid"] = pid
        meta["process_identity"] = f"boot:{pid}"
    if agent_session is not None:
        meta["agent_session"] = agent_session
    if parent_timestamp is not None:
        meta["parent_timestamp"] = parent_timestamp
    if stopped_at is not None:
        meta["stopped_at"] = stopped_at
    if extra_meta:
        meta.update(extra_meta)
    (artifact_dir / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    if done is not None:
        (artifact_dir / "done.json").write_text(json.dumps(done), encoding="utf-8")
    if waiting is not None:
        (artifact_dir / "waiting.json").write_text(
            json.dumps(waiting), encoding="utf-8"
        )
    if pending_question is not None:
        (artifact_dir / "pending_question.json").write_text(
            json.dumps(pending_question), encoding="utf-8"
        )
    return artifact_dir


def root_turn(projects_dir: Path, timestamp: str = "20261219100000") -> Path:
    return write_turn(
        projects_dir,
        timestamp=timestamp,
        name="worker",
        done={"outcome": "completed", "model": "gpt-test"},
    )


def gate_meta(
    *,
    kind: str,
    state: str,
    gate_id: str,
    notification_id: str,
    stop_status: str | None = None,
    selected: list[str] | None = None,
    followup_outcome: str | None = None,
    followup_agent: str | None = None,
    followup_error: str | None = None,
    next_action: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "turn_kind": "gate",
        "agent_session_role": "gate",
        "gate_id": gate_id,
        "gate_kind": kind,
        "gate_state": state,
        "gate_notification_id": notification_id,
    }
    if stop_status is not None:
        meta["gate_stop_status"] = stop_status
    if selected is not None:
        meta["gate_selected_option_ids"] = selected
    if followup_outcome is not None:
        meta["gate_followup_outcome"] = followup_outcome
    if followup_agent is not None:
        meta["gate_followup_agent"] = followup_agent
    if followup_error is not None:
        meta["gate_followup_error"] = followup_error
    if next_action is not None:
        meta["gate_next_action"] = next_action
    if extra:
        meta.update(extra)
    return meta


def gated_done(meta: dict[str, Any], *, outcome: str = "gated") -> dict[str, Any]:
    marker: dict[str, Any] = {
        "outcome": outcome,
        "gate_state": meta.get("gate_state"),
        "status_label": meta.get("gate_stop_status"),
    }
    for key in (
        "name",
        "workspace_num",
        "gate_id",
        "gate_kind",
        "gate_notification_id",
        "gate_followup_agent",
        "gate_followup_outcome",
        "gate_followup_error",
        "gate_selected_option_ids",
    ):
        if key in meta:
            marker[key] = meta[key]
    return marker


def monitor_meta(
    *,
    state: str,
    monitor_id: str,
    stop_status: str | None = None,
    followup_outcome: str | None = None,
    followup_agent: str | None = None,
    followup_error: str | None = None,
    supervisor: bool = False,
    completion_ref: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "turn_kind": "monitor",
        "agent_session_role": "monitor",
        "monitor_id": monitor_id,
        "monitor_state": state,
    }
    if stop_status is not None:
        meta["monitor_stop_status"] = stop_status
    if followup_outcome is not None:
        meta["monitor_followup_outcome"] = followup_outcome
    if followup_agent is not None:
        meta["monitor_followup_agent"] = followup_agent
    if followup_error is not None:
        meta["monitor_followup_error"] = followup_error
    if supervisor:
        meta["monitor_supervisor_identity"] = "sup:1"
        meta["monitor_pgid"] = 1234
    if completion_ref is not None:
        meta["monitor_completion_ref"] = completion_ref
    if extra:
        meta.update(extra)
    return meta


def monitored_done(
    meta: dict[str, Any], *, outcome: str = "monitored"
) -> dict[str, Any]:
    marker: dict[str, Any] = {
        "outcome": outcome,
        "status_label": meta.get("monitor_stop_status"),
    }
    for key in (
        "name",
        "workspace_num",
        "monitor_id",
        "monitor_state",
        "monitor_followup_agent",
        "monitor_followup_outcome",
        "monitor_followup_error",
    ):
        if key in meta:
            marker[key] = meta[key]
    return marker


def assert_pending_cleared(result: HostCompletion) -> None:
    assert result.pending_gate_id is None
    assert result.pending_notification_id is None
    assert result.pending_gate_kind is None
