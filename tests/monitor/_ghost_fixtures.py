"""Real named monitor rows with controllable checkpoint boundaries."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sase.procs.models import (
    ProcObservedSettlementOutcome,
    ProcReserve,
    ProcSettlement,
    ProcSupervisorClaim,
)
from sase.procs.runtime import proc_request_sidecar_path, write_json_atomic
from sase.procs.store import begin_proc_settlement, claim_proc_supervisor, reserve_proc

from ._fixtures import DEAD_PID, make_starter_agent

MONITOR_ID = "abc123def456"
TIMESTAMP = "20260906120000"
NOW = "2026-09-06T12:00:00Z"


def seed_monitor(
    tmp_path: Path,
    *,
    status: str = "success",
    pid: int | None = DEAD_PID,
    tags: tuple[str, ...] = (),
    followup: dict[str, Any] | None = None,
    claim: dict[str, Any] | None = None,
    origin: str = "monitor",
) -> Path:
    path = Path(
        make_starter_agent(
            "proj",
            TIMESTAMP,
            "acme--mon",
            agent_session="acme",
            agent_session_role="monitor",
            turn_kind="monitor",
            monitor_id=MONITOR_ID,
            proc_id=MONITOR_ID,
            monitor_state="running",
            monitor_command="true",
            monitor_cwd=str(tmp_path),
            cl_name="acme",
        )
    )
    reserve_proc(
        ProcReserve(
            proc_id=MONITOR_ID,
            label="monitor",
            argv=["true"],
            cwd=str(tmp_path),
            created_at=NOW,
            log_path=str(path / "live_reply.md"),
            log_owner="artifacts",
            origin=origin,
            project="proj",
            proc_name="acme--mon",
            tags=list(tags),
            request_fingerprint="monitor-start",
            reserved_by="starter",
        )
    )
    write_json_atomic(
        proc_request_sidecar_path(MONITOR_ID),
        {
            "artifacts_dir": str(path),
            "followup": {"kind": "monitor", **(followup or {})},
            "workspace_claim": claim,
        },
    )
    if status == "pending":
        return path
    claim_proc_supervisor(ProcSupervisorClaim(MONITOR_ID, "owner", NOW, pid=pid))
    if status == "running":
        return path
    code, reason = (0, "success") if status == "success" else (-15, "stop")
    begin_proc_settlement(
        ProcSettlement(
            MONITOR_ID,
            "owner",
            NOW,
            exit_code=code,
            outcome=ProcObservedSettlementOutcome(status, reason, NOW, code),
        )
    )
    return path
