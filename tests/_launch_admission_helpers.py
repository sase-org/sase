"""Shared fixtures for launch-admission tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sase.agent.launch_admission import dispatch_typed_launch_request
from sase.agent.launch_types import AgentLaunchResult
from sase.core.agent_launch_wire import (
    AgentUnitWire,
    HoldFieldsWire,
    LaunchPlanWire,
    LaunchUnitWire,
    ProcUnitWire,
    WaitTargetWire,
    agent_launch_wire_to_json_dict,
)
from sase.macro.code_value import CodeValue
from sase.procs.models import DETACHED_PROC_KIND, Proc
from sase.procs.store import append_proc


def agent_result(tmp_path: Path, name: str = "reviewer") -> AgentLaunchResult:
    return AgentLaunchResult(
        pid=321,
        workspace_num=2,
        workspace_dir=str(tmp_path / "ws"),
        output_path=str(tmp_path / "out.log"),
        agent_name=name,
    )


def code() -> CodeValue:
    return CodeValue(
        source="just check",
        language="bash",
        info_string=None,
        digest="b" * 64,
        preview="just check",
    )


def run_plan(
    tmp_path: Path,
    launch_plan: LaunchPlanWire,
    *,
    request_id: str = "req",
    **kwargs: Any,
) -> Any:
    response_dir = tmp_path / "bundle"
    response_dir.mkdir(exist_ok=True)
    result = dispatch_typed_launch_request(
        response_dir,
        {
            "request_id": request_id,
            "typed_plan": agent_launch_wire_to_json_dict(launch_plan),
            "dispatch": {"cwd": str(tmp_path), "prompt": "Do work"},
        },
        spawn_coordinator=False,
        **kwargs,
    )
    return result, response_dir


def add_proc_record(proc_id: str, status: str = "running") -> None:
    """Store the proc row a fake dispatcher claims to have launched."""
    append_proc(
        Proc(
            proc_id=proc_id,
            label="build",
            kind=DETACHED_PROC_KIND,
            status=status,
            command=["bash", "script.sh"],
            cwd="/tmp",
            origin="test",
            created_at="2026-12-12T00:00:00+00:00",
            log_path="/tmp/proc.log",
        )
    )


def add_agent_record(
    name: str,
    *,
    timestamp: str = "20261212100000",
    outcome: str | None = None,
    **meta: object,
) -> Path:
    """Store the artifacts of an agent a fake dispatcher claims to have launched.

    The agent counts as finished once it has an *outcome*.
    """
    from sase.core.paths import sase_projects_dir

    artifacts_dir = sase_projects_dir() / "sase" / "artifacts" / "ace-run" / timestamp
    artifacts_dir.mkdir(parents=True)
    (artifacts_dir / "agent_meta.json").write_text(
        json.dumps({"name": name, **meta}), encoding="utf-8"
    )
    if outcome is not None:
        finish_agent_record(artifacts_dir, outcome)
    _rebuild_agent_artifact_index()
    return artifacts_dir


def finish_agent_record(artifacts_dir: Path, outcome: str, **done: object) -> None:
    (artifacts_dir / "done.json").write_text(
        json.dumps({"outcome": outcome, **done}), encoding="utf-8"
    )
    _rebuild_agent_artifact_index()


def _rebuild_agent_artifact_index() -> None:
    from sase.core.agent_scan_facade import (
        default_agent_artifact_index_path,
        rebuild_agent_artifact_index,
    )
    from sase.core.paths import sase_projects_dir

    rebuild_agent_artifact_index(
        default_agent_artifact_index_path(), sase_projects_dir()
    )


def plan(*units: LaunchUnitWire) -> LaunchPlanWire:
    return LaunchPlanWire(
        schema_version=2,
        launch_kind="multi_prompt",
        selected_project="sase",
        content_digest="d" * 64,
        units=list(units),
        approval_preview=["LaunchPlan v2"],
    )


def agent_unit(
    logical_id: str,
    *,
    source_order: int = 0,
    waits: list[WaitTargetWire] | None = None,
    condition: Any = None,
    hold: HoldFieldsWire | None = None,
) -> LaunchUnitWire:
    return LaunchUnitWire(
        logical_id=logical_id,
        source_order=source_order,
        payload=AgentUnitWire(
            prompt="Do work",
            identity="reviewer",
            identity_explicit=True,
            hold=hold,
        ),
        waits=list(waits or []),
        condition=condition,
    )


def proc_unit(
    logical_id: str,
    cwd: Path,
    *,
    source_order: int = 0,
    waits: list[WaitTargetWire] | None = None,
    proc_name: str | None = None,
    condition: Any = None,
    queue_capacity: int | None = None,
    wait_priority: int | None = None,
    queue_weight: float | None = None,
    queue_weight_explicit: bool = False,
    hold: HoldFieldsWire | None = None,
) -> LaunchUnitWire:
    return LaunchUnitWire(
        logical_id=logical_id,
        source_order=source_order,
        payload=ProcUnitWire(
            code=code(),
            proc_name=proc_name,
            workspace=False,
            cwd=str(cwd),
            queue_capacity=queue_capacity,
            wait_priority=wait_priority,
            queue_weight=queue_weight,
            queue_weight_explicit=queue_weight_explicit,
            hold=hold,
        ),
        waits=list(waits or []),
        condition=condition,
    )
