"""On-disk journal, sidecar, and unit receipts for launch admission."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.core.agent_launch_wire import (
    AgentUnitWire,
    LAUNCH_ADMISSION_JOURNAL_SCHEMA_VERSION,
    LaunchPlanWire,
    LaunchUnitWire,
)
from sase.core.atomic_json import write_json_marker_atomic

ADMISSION_DIRNAME = "launch_admission"
JOURNAL_FILENAME = "journal.jsonl"
SIDECAR_FILENAME = "sidecar.json"
STARTED_FILENAME = "started.json"
RECEIPT_FILENAME = "receipt.json"
CANCEL_FILENAME = "cancel.json"
LOCK_FILENAME = "lock"
UNITS_DIRNAME = "units"
COORDINATOR_LOG_FILENAME = "coordinator.log"
START_ACK_TIMEOUT_SECONDS = 20.0
STOP_TERM_SECONDS = 5.0
STOP_KILL_SECONDS = 1.0
POLL_SECONDS = 0.05
MAX_IDLE_POLL_SECONDS = 1.0
COORDINATOR_ENV = "SASE_LAUNCH_ADMISSION_COORDINATOR"


def admission_dir(response_dir: Path) -> Path:
    return response_dir / ADMISSION_DIRNAME


def write_sidecar(root: Path, data: Mapping[str, Any], plan: LaunchPlanWire) -> None:
    write_json_marker_atomic(
        root / SIDECAR_FILENAME,
        {
            "schema_version": LAUNCH_ADMISSION_JOURNAL_SCHEMA_VERSION,
            "request_id": str(data.get("request_id") or ""),
            "plan_digest": plan.content_digest,
            "plan_schema_version": plan.schema_version,
            "pid": os.getpid(),
            "updated_at_unix": time.time(),
        },
    )


def append_journal(root: Path, entry: dict[str, Any]) -> None:
    path = root / JOURNAL_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(entry, sort_keys=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(payload)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def read_journal(root: Path) -> list[dict[str, Any]]:
    path = root / JOURNAL_FILENAME
    if not path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            entries.append(parsed)
    return entries


def read_unit_states(root: Path) -> dict[str, dict[str, Any]]:
    """Return how far each unit got, from the journal and the unit receipts.

    A receipt is written before the journal says that its unit was launched.
    """
    from sase.agent.launch_producer_settlement import PRODUCER_EVIDENCE_KEYS
    from sase.core.agent_launch_facade import reconcile_admission_journal

    states = reconcile_admission_journal(read_journal(root))
    for path in (root / UNITS_DIRNAME).glob("*.json"):
        if path.name.endswith(".hold.json"):
            continue
        receipt = read_json(path)
        if receipt is None:
            continue
        logical_id = str(receipt.get("logical_id") or "")
        identity = receipt.get("identity")
        state = states.get(logical_id)
        if state is None or not isinstance(identity, str) or not identity:
            continue
        state["identity"] = identity
        for key in (
            "dispatch_target",
            "workspace_reference",
            "operation_key",
            "locator",
            "receipt_state",
            "uncertain",
            *PRODUCER_EVIDENCE_KEYS,
        ):
            value = receipt.get(key)
            if value is not None:
                state[key] = value
    return states


def next_journal_seq(root: Path) -> int:
    seq = 1
    for entry in read_journal(root):
        try:
            seq = max(seq, int(entry.get("seq") or 0) + 1)
        except (TypeError, ValueError):
            continue
    return seq


def write_unit_receipt(
    root: Path,
    *,
    logical_id: str,
    fingerprint: str,
    identity: str,
    unit: LaunchUnitWire | None = None,
    extra: Mapping[str, Any] | None = None,
    producer: Mapping[str, str | int] | None = None,
) -> None:
    """Persist one launched unit's receipt.

    *producer* is the spawn evidence from
    :func:`sase.agent.launch_producer_settlement.launched_agent_evidence`, kept
    so a restarted coordinator can still tell when that agent settles.
    """
    units_dir = root / UNITS_DIRNAME
    payload: dict[str, Any] = {
        "logical_id": logical_id,
        "fingerprint": fingerprint,
        "identity": identity,
    }
    if unit is not None and isinstance(unit.payload, AgentUnitWire):
        if unit.payload.queue_capacity is not None:
            payload["queue_capacity"] = unit.payload.queue_capacity
            payload["queue_capacity_explicit"] = True
        elif unit.payload.queue_capacity_multiplier is not None:
            payload["queue_capacity_multiplier"] = (
                unit.payload.queue_capacity_multiplier
            )
        if unit.payload.queue_weight is not None:
            payload["queue_weight"] = unit.payload.queue_weight
        payload["queue_weight_explicit"] = unit.payload.queue_weight_explicit
        if unit.payload.workspace_reference:
            payload["workspace_reference"] = unit.payload.workspace_reference
        if unit.payload.dispatch_target:
            payload["dispatch_target"] = unit.payload.dispatch_target
    if extra:
        for key in (
            "dispatch_target",
            "workspace_reference",
            "operation_key",
            "locator",
            "receipt_state",
            "uncertain",
        ):
            value = extra.get(key)
            if value is not None:
                payload[key] = value
    payload.update(producer or {})
    write_json_marker_atomic(
        units_dir / f"{logical_id}.json",
        payload,
    )


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def append_coordinator_log(
    root: Path,
    event: str,
    **fields: Any,
) -> None:
    """Append one structured lifecycle line to ``coordinator.log``.

    Each line is a JSON object with ``event``, ``pid``, and a unix timestamp
    plus caller fields (``swap_generation``, ``reason``). Failures to write
    never break the coordinator.
    """
    path = root / COORDINATOR_LOG_FILENAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "event": event,
            "pid": os.getpid(),
            "at_unix": time.time(),
            **fields,
        }
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, sort_keys=True))
            handle.write("\n")
    except OSError:
        return


def live_coordinator_pid(
    response_dir: Path,
    *,
    request_id: str | None = None,
    plan_digest: str | None = None,
) -> int | None:
    """Return the live coordinator pid from ``started.json``, or ``None``.

    A marker without ``process_identity`` keeps pid-only liveness so
    coordinators already running across the upgrade stay recognized.
    """
    from sase.ace.hooks.processes import is_process_running
    from sase.core.process_identity import process_identity_matches

    started = read_json(admission_dir(response_dir) / STARTED_FILENAME)
    if not isinstance(started, dict):
        return None
    if request_id is not None and str(started.get("request_id") or "") != request_id:
        return None
    if plan_digest is not None and str(started.get("plan_digest") or "") != plan_digest:
        return None
    pid = started.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    if not is_process_running(pid):
        return None
    if not process_identity_matches(pid, started.get("process_identity")):
        return None
    return pid
