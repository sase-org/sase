"""Real hijack ledger records for bead-work tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sase.agent.hijack import ledger


def hold_agent(
    artifact_dir: Path,
    name: str,
    *,
    state: str = "held",
    session: str | None = None,
) -> dict[str, Any]:
    """Hijack the agent in *artifact_dir*: a ledger record plus its marker.

    ``done.json`` is what makes a held agent look finished to any reader that
    does not ask the ledger.
    """
    record = ledger.new_requested_record(
        hijack_id=f"hijack-{artifact_dir.name}",
        agent_name=name,
        artifacts_dir=str(artifact_dir),
        session=session,
        scope=ledger.HIJACK_SCOPE_LLM,
    )
    record["state"] = state
    (artifact_dir / "waiting.json").unlink(missing_ok=True)
    (artifact_dir / "done.json").write_text(
        json.dumps({"outcome": "hijacked"}), encoding="utf-8"
    )
    return ledger.create_record(record)


def settle_hold(record: dict[str, Any], action: str) -> dict[str, Any]:
    """Resolve a held record through the real ledger state machine."""
    resolving = ledger.cas_advance_record(
        record, {"event": "begin_resolution", "action": action, "resolver_pid": 1}
    )
    if action != "dismiss":
        resolving = ledger.cas_advance_record(
            resolving,
            {"event": "record_launch", "stage": "launched", "successor_pid": 2},
        )
    return ledger.cas_advance_record(resolving, {"event": "complete_resolution"})
