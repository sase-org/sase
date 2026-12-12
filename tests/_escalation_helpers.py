"""Shared builders for escalation tests over the real ledger and artifacts.

Not a conftest so files opt in by importing the builders directly.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sase.agent.escalation_ledger import apply_incident_event, episode_key_for
from sase.core.agent_scan_facade import (
    default_agent_artifact_index_path,
    rebuild_agent_artifact_index,
)
from sase.core.paths import sase_projects_dir
from tests.monitor._fixtures import DEAD_PID, make_starter_agent

LANE = "lane"
ORIGIN_NAME = f"{LANE}--0"
SUCCESSOR_NAME = f"{LANE}--esc"
QUESTION = "Ship the withheld change?"


def rfc3339(moment: float) -> str:
    return datetime.fromtimestamp(moment, tz=UTC).isoformat().replace("+00:00", "Z")


def withheld_questions() -> list[dict[str, Any]]:
    return [{"question": QUESTION, "options": [{"label": "Yes"}, {"label": "No"}]}]


def lineage_meta(incident_id: str, *, trigger: str = "question") -> dict[str, str]:
    return {
        "incident_id": incident_id,
        "trigger": trigger,
        "from_rung": "@medium",
        "to_rung": "@xlarge",
        "predecessor": ORIGIN_NAME,
    }


def reserve_incident(
    incident_id: str,
    payload: dict[str, Any],
    *,
    at: float,
    trigger: str = "question",
    staged_id: str = "stage-1",
    episode_key: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Reserve one incident in the real ledger and return it."""
    result = apply_incident_event(
        {
            "event": "reserve",
            "incident_id": incident_id,
            "trigger": trigger,
            "episode_key": episode_key
            or episode_key_for(trigger=trigger, session_id=f"{LANE}-{incident_id}"),
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "concrete": "claude/opus@xhigh",
            "predecessor": ORIGIN_NAME,
            "payload": payload,
            "staged_identity": staged_id,
            "at": rfc3339(at),
        }
    )
    return dict(result["incident"])


def launch_reserved(
    incident_id: str,
    *,
    at: float,
    successor: str = SUCCESSOR_NAME,
    staged_id: str = "stage-1",
) -> dict[str, Any]:
    """Move a reserved incident to ``launched`` at a chosen moment."""
    result = apply_incident_event(
        {
            "event": "launch",
            "incident_id": incident_id,
            "staged_identity": staged_id,
            "launch_identity": f"{staged_id}:launch",
            "successor": successor,
            "at": rfc3339(at),
        }
    )
    return dict(result["incident"])


def make_member(
    project: str,
    timestamp: str,
    name: str,
    *,
    done: dict[str, Any] | None = None,
    pid: int = DEAD_PID,
    **meta: object,
) -> str:
    """Create one real agent-session member, dead by default."""
    artifacts_dir = make_starter_agent(
        project, timestamp, name, agent_session=LANE, pid=pid, **meta
    )
    if done is not None:
        (Path(artifacts_dir) / "done.json").write_text(
            json.dumps(done), encoding="utf-8"
        )
    return artifacts_dir


def update_json(path: Path, **fields: object) -> None:
    """Merge *fields* into one JSON marker, creating it when absent."""
    current = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    path.write_text(json.dumps({**current, **fields}), encoding="utf-8")


def write_stage_meta(artifacts: Path, **fields: object) -> None:
    """Write the metadata of the agent whose turn is staging a handoff."""
    payload = {
        "name": "sess--code",
        "agent_session": "sess",
        **fields,
    }
    (artifacts / "agent_meta.json").write_text(json.dumps(payload), encoding="utf-8")


def rebuild_index() -> None:
    """Index the artifacts written directly to disk by a test."""
    rebuild_agent_artifact_index(
        default_agent_artifact_index_path(), sase_projects_dir()
    )


__all__ = [
    "LANE",
    "ORIGIN_NAME",
    "QUESTION",
    "SUCCESSOR_NAME",
    "launch_reserved",
    "lineage_meta",
    "make_member",
    "rebuild_index",
    "reserve_incident",
    "rfc3339",
    "update_json",
    "withheld_questions",
    "write_stage_meta",
]
