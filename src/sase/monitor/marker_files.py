"""Read one monitor member's own marker files, with no proc-store overlay.

Reconciliation decides from this raw view: the proc overlay applied by
:func:`sase.monitor.store.read_monitor_marker` can make a record that never
finished settling look settled.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from typing import Any

from sase.core.agent_scan_wire import AgentArtifactRecordWire
from sase.core.agent_scan_wire_agent_session_turn import (
    AgentSessionTurnWire,
    agent_session_turn_from_mapping,
)
from sase.core.agent_scan_wire_markers import (
    AgentMetaWire,
    DoneMarkerWire,
    WorkflowStateWire,
)
from sase.core.staged_handoff import project_monitor_turn_state
from sase.core.wire import known_field_kwargs, with_agent_session_keys

from .models import MonitorRecord


def read_monitor_marker_files(
    project_name: str,
    artifacts_dir: str,
) -> MonitorRecord | None:
    """Return the record *artifacts_dir*'s own markers describe, or ``None``."""
    raw_meta = _read_json_object(os.path.join(artifacts_dir, "agent_meta.json"))
    if raw_meta is None:
        return None
    raw_done = _read_json_object(os.path.join(artifacts_dir, "done.json"))
    raw_workflow = _read_json_object(os.path.join(artifacts_dir, "workflow_state.json"))

    meta_kwargs = known_field_kwargs(AgentMetaWire, with_agent_session_keys(raw_meta))
    # legacy sase-shell spelling: pre-rename marker files carry
    # ``agent_family*`` / ``family_shell`` / ``agent_session_shell`` keys.
    meta_kwargs["agent_session_turn"] = _with_held_projection(
        agent_session_turn_from_mapping(raw_meta), raw_meta
    )
    meta_kwargs.pop("agent_session_shell", None)
    from sase.plan_chain import turn_kind_value

    meta_kwargs["turn_kind"] = turn_kind_value(raw_meta)
    meta_kwargs.pop("shell_kind", None)
    done_kwargs = None
    if raw_done is not None:
        done_kwargs = known_field_kwargs(
            DoneMarkerWire, with_agent_session_keys(raw_done)
        )
        done_kwargs["agent_session_turn"] = agent_session_turn_from_mapping(raw_done)
        done_kwargs.pop("agent_session_shell", None)
    record = AgentArtifactRecordWire(
        project_name=project_name,
        project_dir="",
        project_file="",
        workflow_dir_name="",
        artifact_dir=artifacts_dir,
        timestamp=os.path.basename(artifacts_dir.rstrip("/")),
        agent_meta=AgentMetaWire(**meta_kwargs),
        done=DoneMarkerWire(**done_kwargs) if done_kwargs is not None else None,
        workflow_state=(
            WorkflowStateWire(status=str(raw_workflow.get("status") or "running"))
            if raw_workflow is not None
            else None
        ),
    )
    try:
        return MonitorRecord.from_record(record)
    except ValueError:
        return None


def read_monitor_meta(artifacts_dir: str, monitor_id: str) -> dict[str, Any]:
    """Return *monitor_id*'s raw metadata, or ``{}`` when it is not there."""
    from ._proc_adapter_helpers import read_meta

    return read_meta(artifacts_dir, monitor_id)


def _with_held_projection(
    turn: AgentSessionTurnWire | None, raw_meta: dict[str, Any]
) -> AgentSessionTurnWire | None:
    """Project a held stage as the artifact scanner does.

    The flag means nothing once the monitor has left ``staged``.
    """
    if turn is None or not raw_meta.get("monitor_stage_held"):
        return turn
    return replace(turn, state=project_monitor_turn_state(turn.state, True))


def _read_json_object(path: str) -> dict[str, Any] | None:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    return data if isinstance(data, dict) else None


__all__ = ["read_monitor_marker_files", "read_monitor_meta"]
