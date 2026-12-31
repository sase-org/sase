"""Running turns that ask for a role against the real admission engine."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

from sase.agent.role_request import request_role
from sase.agent.staged_handoff import read_staged_handoff
from sase.axe.run_agent_helpers import create_followup_artifacts
from tests._queue_role_weight_helpers import (
    ROLE_WEIGHTS,
    machine,
    planner,
    read_turn,
    role_weights,
)

ASKING = "20261229120000"
OTHER = "20261229120100"
WHY = "Run cargo test to confirm the claim race"


@contextmanager
def worker_machine(limit: int) -> Iterator[None]:
    """A machine of *limit* units on which a worker weighs 4."""
    with (
        role_weights(ROLE_WEIGHTS),
        machine(limit),
        patch("sase.axe.role_grant.get_max_running_agents", return_value=limit),
    ):
        yield


def ask(path: Path | str, role: str = "worker", reason: str = WHY) -> Any:
    """Ask as the turn in *path* would, from a command that it runs."""
    env = {"SASE_AGENT": "1", "SASE_ARTIFACTS_DIR": str(path)}
    with patch.dict(os.environ, env):
        return request_role(role, reason)


def other_agent(home: Path, weight: float, timestamp: str = OTHER) -> Path:
    """Write another session's running turn."""
    return planner(
        home,
        timestamp,
        name=f"{timestamp}--plan",
        agent_session=timestamp,
        queue_weight=weight,
        queue_weight_explicit=True,
        pid=os.getppid(),
    )


def staged_payload(path: Path | str) -> dict[str, Any]:
    record = read_staged_handoff(str(path))
    assert record is not None and record["kind"] == "pipe"
    return record["payload"]


def next_turn(root: Path, payload: dict[str, Any], **kwargs: Any) -> str:
    """Create the turn that *payload* staged, as the pipe adopter does."""
    session = read_turn(root)["agent_session"]
    return create_followup_artifacts(
        "proj",
        read_turn(root),
        "--worker",
        root.name,
        agent_name_override=f"{session}--worker",
        workflow_name=session,
        agent_session_role="worker",
        relationships={"role_grant": payload["role_grant"]},
        prev_artifacts_dir=str(root),
        **kwargs,
    )


def weight_and_role(path: Path | str) -> tuple[Any, Any, Any]:
    meta = read_turn(path)
    return (
        meta.get("queue_weight"),
        meta.get("queue_weight_explicit"),
        meta.get("agent_role"),
    )


def edit_turn(path: Path | str, **fields: Any) -> None:
    (Path(path) / "agent_meta.json").write_text(
        json.dumps({**read_turn(path), **fields}), encoding="utf-8"
    )
