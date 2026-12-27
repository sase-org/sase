"""Builders for a turn whose staged handoff broke during its adoption.

The shape follows ``bob-cli-181--code`` on 2026-12-27: a finished coding turn,
settled finalizers, a dead runner, and a held receipt that records the import
error of a sase update.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from sase.agent.staged_handoff import (
    STAGED_HANDOFF_FILENAME,
    acquire_adoption_lock,
    build_gate_staged_record,
    build_monitor_staged_record,
    build_pipe_staged_record,
    write_adoption_receipt,
    write_staged_handoff_response,
    write_staged_successor_locked,
)

STAGED_ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
OTHER_STAGED_ID = "bbbbbbbb-cccc-4ddd-8eee-ffffffffffff"
MONITOR_ID = "2xptpga29f0v"
AGENT_NAME = "held-handoff--code"
ERROR = (
    "ImportError: cannot import name 'cut_off_age_seconds' from "
    "'sase.procs.runtime' (/opt/sase/src/sase/procs/runtime.py)"
)
#: The update moved the source under the runner, so the frames quote lines that
#: have nothing to do with the failure.
TRACEBACK = f"""Traceback (most recent call last):
  File "/opt/sase/src/sase/axe/run_agent_exec.py", line 467, in _run_execution_loop_bound
            raise

    ...<2 lines>...
    if not was_killed():
    ^^^^^^^^^
  File "/opt/sase/src/sase/procs/submission.py", line 44, in <module>
    from .runtime import (
{ERROR}
"""
FAILED_AT = datetime(2026, 12, 27, 2, 40, 44, tzinfo=UTC)
#: No such process on any test machine.
DEAD_PID = 2**22 + 1


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_receipt(
    origin: Path,
    *,
    outcome: str = "handoff_not_adopted",
    staged_id: str = STAGED_ID,
    reason: str = f"staged monitor adoption failed: {ERROR}",
    refs: dict[str, Any] | None = None,
    adopted_at: str = "2026-12-27T02:40:44Z",
) -> None:
    receipt: dict[str, Any] = {
        "staged_id": staged_id,
        "adopted_at": adopted_at,
        "outcome": outcome,
    }
    if outcome == "adopted":
        receipt["refs"] = refs or {}
    else:
        receipt["reason"] = reason
    write_adoption_receipt(receipt, artifacts_dir=str(origin))


def write_member(tmp_path: Path, origin: Path) -> Path:
    """Create the staged monitor member that *origin* handed to."""
    member = tmp_path / "artifacts" / "ace-run" / "20261226213812"
    write_json(
        member / "agent_meta.json",
        {
            "name": "held-handoff--mon",
            "agent_session": "held-handoff",
            "agent_session_role": "monitor",
            "monitor_id": MONITOR_ID,
            "monitor_staged_id": STAGED_ID,
            "monitor_state": "staged",
        },
    )
    write_json(
        member / "staged_monitor_launch.json",
        {"staged_id": STAGED_ID, "monitor_id": MONITOR_ID},
    )
    del origin
    return member


def write_successor(
    tmp_path: Path,
    origin: Path,
    *,
    delivery_state: str = "prepared",
    updates: dict[str, Any] | None = None,
) -> Path:
    """Record the successor turn that *origin* still has to deliver."""
    child = tmp_path / "artifacts" / "ace-run" / "20261226213900"
    write_json(child / "agent_meta.json", {"name": "held-handoff--1"})
    with acquire_adoption_lock(origin):
        write_staged_successor_locked(
            {
                "schema_version": 1,
                "staged_id": STAGED_ID,
                "kind": "pipe",
                "origin_artifacts_dir": str(origin),
                "delivery_state": delivery_state,
                "successor": {
                    "agent_name": "held-handoff--1",
                    "role_suffix": "--1",
                    "artifacts_dir": str(child),
                    "artifacts_timestamp": child.name,
                    "launch_timestamp": child.name,
                    "launch_identity": f"{STAGED_ID}:{child.name}",
                    "prompt_ref": str(origin / "prompt.md"),
                    "prompt_digest": "digest",
                    "project_name": "proj",
                    "project_file": "/tmp/proj/proj.sase",
                    "origin_artifacts_timestamp": origin.name,
                    "cl_name": "held-handoff",
                    "workspace_dir": str(origin.parent),
                    "workspace_num": 1,
                    "is_home_mode": False,
                    "relationships": {},
                    "continuation_refs": {},
                    "loop_state": {},
                    **(updates or {}),
                },
            },
            artifacts_dir=origin,
        )
    return child


def held_origin(tmp_path: Path, kind: str = "monitor", *, pid: int = DEAD_PID) -> Path:
    """Create the failed turn with its held *kind* handoff."""
    origin = tmp_path / "artifacts" / "ace-run" / "20261226141548"
    write_json(
        origin / "agent_meta.json",
        {
            "name": AGENT_NAME,
            "pid": pid,
            "lifecycle_phase": "finalizing",
            "workspace_dir": str(tmp_path / "workspace"),
            "booted_at": "2026-12-26T19:15:50+00:00",
            "finalizer_status": {
                "phase": "settled",
                "status": "success",
                "run_id": "run-1",
                "plan_digest": "digest-1",
                "started_at": FAILED_AT.timestamp() - 5,
            },
        },
    )
    write_json(
        origin / "done.json",
        {
            "outcome": "failed",
            "name": AGENT_NAME,
            "error": ERROR,
            "traceback": TRACEBACK,
            "finished_at": FAILED_AT.timestamp(),
            "workspace_dir": str(tmp_path / "workspace"),
            "failure_facts": {
                "schema_version": 1,
                "lifecycle_phase": "finalizing",
                "skew_suspect": True,
                "exception_chain": [
                    {
                        "type": "ImportError",
                        "qualname": "ImportError",
                        "module": "builtins",
                        "message": ERROR.partition(": ")[2],
                    }
                ],
                "import_error": {
                    "name": "sase.procs.runtime",
                    "path": "/opt/sase/src/sase/procs/runtime.py",
                    "missing_symbol": "cut_off_age_seconds",
                },
                "frames": [],
            },
            "recovery": {
                "state": "pending",
                "requested_at": FAILED_AT.isoformat(),
            },
        },
    )
    write_json(origin / "finalizer_result.json", {"status": "success", "instances": []})
    if kind == "monitor":
        member = write_member(tmp_path, origin)
        record = build_monitor_staged_record(
            payload={"monitor_id": MONITOR_ID, "member_artifacts_dir": str(member)},
            dirty_obligations_at_stage=[],
            staged_id=STAGED_ID,
        )
    elif kind == "pipe":
        record = build_pipe_staged_record(
            payload={"prompt": "continue", "reason": "hand off"}, staged_id=STAGED_ID
        )
    else:
        assert kind == "gate"
        record = build_gate_staged_record(
            staged_id=STAGED_ID,
            payload=_gate_payload(origin),
            successor_workspace="inherit",
            carry_allowed=True,
        )
    write_json(origin / STAGED_HANDOFF_FILENAME, dict(record))
    write_staged_handoff_response(
        STAGED_ID, "The turn's own answer.", artifacts_dir=str(origin)
    )
    write_receipt(origin, reason=f"staged {kind} adoption failed: {ERROR}")
    return origin


def _gate_payload(origin: Path) -> dict[str, Any]:
    from sase.core.staged_handoff import build_gate_staged_payload

    return build_gate_staged_payload(
        {
            "request_id": "stage-1",
            "spec": {"request_id": "stage-1", "resources": []},
            "auto": {"decision": {}, "policy_block": {}, "auto_execute": False},
            "resources": [],
            "creator": {
                "project": "proj",
                "project_file": "/tmp/proj.sase",
                "artifacts_dir": str(origin),
                "timestamp": origin.name,
                "agent": AGENT_NAME,
            },
            "workspace_mode": "inherit",
        }
    )


def settle_finalizers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Accept the origin's finalizer proof, which these tests do not rebuild."""
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_recovery_facts.finalizer_settlement_refusal",
        lambda *_args, **_kwargs: None,
    )
