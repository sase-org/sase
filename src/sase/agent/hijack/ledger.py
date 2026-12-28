"""Durable Agent Hijack records under ``~/.sase/agent_hijacks/``.

Active records live in the ledger root; terminal records move to
``settled/`` so hot reads stay O(unresolved). Exclusive create uses
``O_EXCL`` (via ``atomic_write_json(..., exclusive=True)``). Later
transitions re-read under an ``fcntl`` lock and CAS on ``revision``
through the Rust ``advance_agent_hijack_record`` state machine.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from sase.agent.hijack.core import (
    advance_agent_hijack_record,
    agent_hijack_provenance,
    agent_hijack_wire_schema_version,
)
from sase.agent.hijack.locks import acquire_hijack_lock
from sase.core import paths
from sase.core.time import get_timezone
from sase.notification_gates.durability import atomic_write_json

LEDGER_DIRNAME = "agent_hijacks"
SETTLED_DIRNAME = "settled"
TARGET_INDEX_DIRNAME = "target_index"
TARGET_INDEX_LOCKNAME = "target_index.lock"

#: How long a hijack may take from reserving its target to writing its record.
_RESERVATION_SECONDS = 60.0

TERMINAL_STATES = frozenset(
    {
        "cancelled",
        "resolved",
        "dismissed",
        "expired",
        "stop_failed",
        "finished_first",
    }
)

HIJACK_EVENT_BEGIN_STOP = "begin_stop"
HIJACK_EVENT_LATCH = "latch"
HIJACK_EVENT_APPLY_LATCH = "apply_latch"
HIJACK_EVENT_CANCEL_LATCH = "cancel_latch"
HIJACK_EVENT_MOOT_LATCH = "moot_latch"
HIJACK_EVENT_STOP_BLOCKED = "stop_blocked"
HIJACK_EVENT_RETRY_STOP = "retry_stop"
HIJACK_EVENT_ABANDON_STOP = "abandon_stop"

#: Ledger state entered when a surviving writer blocks the stop. Custody
#: stays with the hijack and the claim pin stays until an explicit abandon.
HIJACK_STOP_BLOCKED = "stop_blocked"
HIJACK_LATCHED = "latched"
HIJACK_CANCELLED = "cancelled"

#: Stop-mechanism scopes carried on the hijack record.
HIJACK_SCOPE_LLM = "llm"
HIJACK_SCOPE_PROCESSLESS = "processless"
HIJACK_SCOPE_MONITOR = "monitor"
HIJACK_SCOPE_GATE = "gate"


class HijackLedgerConflict(RuntimeError):
    """Raised when a CAS transition loses to a concurrent writer."""


def _hijack_ledger_root() -> Path:
    """Return the hijack ledger root (never inside an artifacts directory)."""
    return paths.sase_subdir(LEDGER_DIRNAME)


def _hijack_settled_dir() -> Path:
    """Return the directory that holds terminal hijack records."""
    return _hijack_ledger_root() / SETTLED_DIRNAME


def target_key_for(project_file: str | None, session_or_agent: str | None) -> str:
    """Return the target-level dedup key for one hijack request.

    ``sha256(project_file + "::" + (session name or agent name))`` is
    stable across TUI and CLI spellings of the same session, so a double
    press or a lost-response retry maps onto one active operation.
    """
    base = f"{project_file or ''}::{session_or_agent or ''}"
    return hashlib.sha256(base.encode("utf-8")).hexdigest()


def _target_index_dir() -> Path:
    return _hijack_ledger_root() / TARGET_INDEX_DIRNAME


def _target_index_path(target_key: str) -> Path:
    safe = "".join(
        ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in target_key
    ).strip("_")
    return _target_index_dir() / f"{safe or 'target'}.json"


def _target_index_lock_path() -> Path:
    return _hijack_ledger_root() / TARGET_INDEX_LOCKNAME


def target_index_lock_path() -> Path:
    """Return the lock path for transactions that claim a target slot."""
    return _target_index_lock_path()


def find_active_record_by_target_key(target_key: str) -> dict[str, Any] | None:
    """Return the active record for *target_key*, if one still needs the workspace."""
    if not target_key:
        return None
    try:
        payload = read_hijack_record_payload(_target_index_path(target_key))
    except Exception:
        payload = None
    if isinstance(payload, dict):
        hijack_id = payload.get("hijack_id")
        if isinstance(hijack_id, str) and hijack_id:
            record = load_record(hijack_id)
            if (
                isinstance(record, dict)
                and str(record.get("state") or "") not in TERMINAL_STATES
                and hijack_record_path(hijack_id).exists()
            ):
                if str(record.get("target_key") or "") in ("", target_key):
                    return record
    for record in list_active_records():
        if str(record.get("target_key") or "") != target_key:
            continue
        if str(record.get("state") or "") in TERMINAL_STATES:
            continue
        return record
    return None


def target_is_reserved(target_key: str, *, except_id: str | None = None) -> bool:
    """Return whether a hijack of *target_key* is under way.

    A hijack reserves its target before it writes a record, so a fresh slot
    counts too. An older one without an active record was left behind by a
    hijack that died. Ask while holding ``target_index_lock_path``.
    """
    active = find_active_record_by_target_key(target_key)
    if active is not None:
        return active["hijack_id"] != except_id
    if (
        except_id
        and (read_hijack_record_payload(_target_index_path(target_key)) or {}).get(
            "hijack_id"
        )
        == except_id
    ):
        return False
    try:
        reserved_at = _target_index_path(target_key).stat().st_mtime
    except OSError:
        return False
    return time.time() - reserved_at < _RESERVATION_SECONDS


def claim_target_slot(target_key: str, hijack_id: str) -> str:
    """Reserve *target_key* for *hijack_id*, returning the winning hijack id.

    The winner is the first active reservation. A loser gets the active
    operation back and must not start a second stop.
    """
    if not target_key:
        return hijack_id
    with acquire_hijack_lock("target_index", _target_index_lock_path(), timeout=10.0):
        return claim_target_slot_locked(target_key, hijack_id)


def claim_target_slot_locked(target_key: str, hijack_id: str) -> str:
    """Claim a target slot while the caller holds ``target_index_lock_path``."""
    if not target_key:
        return hijack_id
    existing = find_active_record_by_target_key(target_key)
    if existing is not None:
        winner = existing.get("hijack_id")
        if isinstance(winner, str) and winner:
            return winner
    path = _target_index_path(target_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, {"target_key": target_key, "hijack_id": hijack_id})
    return hijack_id


def release_target_slot(target_key: str, hijack_id: str) -> None:
    """Release *target_key* when it still maps to *hijack_id*."""
    if not target_key or not hijack_id:
        return
    try:
        with acquire_hijack_lock(
            "target_index", _target_index_lock_path(), timeout=10.0
        ):
            release_target_slot_locked(target_key, hijack_id)
    except Exception:
        pass


def release_target_slot_locked(target_key: str, hijack_id: str) -> None:
    """Release a target slot while the caller holds ``target_index_lock_path``."""
    if not target_key or not hijack_id:
        return
    current = read_hijack_record_payload(_target_index_path(target_key))
    if isinstance(current, dict) and current.get("hijack_id") == hijack_id:
        try:
            _target_index_path(target_key).unlink(missing_ok=True)
        except OSError:
            pass


def _release_target_index_if_owner(record: dict[str, Any]) -> None:
    target_key = record.get("target_key")
    hijack_id = record.get("hijack_id")
    if not isinstance(target_key, str) or not target_key:
        return
    if not isinstance(hijack_id, str) or not hijack_id:
        return
    release_target_slot(target_key, hijack_id)


def _safe_hijack_id(hijack_id: str) -> str:
    cleaned = "".join(
        ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in hijack_id
    ).strip("_")
    return cleaned or "hijack"


def hijack_record_path(hijack_id: str, *, settled: bool = False) -> Path:
    """Return the JSON path for one hijack id."""
    name = f"{_safe_hijack_id(hijack_id)}.json"
    directory = _hijack_settled_dir() if settled else _hijack_ledger_root()
    return directory / name


def hijack_record_lock_path(hijack_id: str) -> Path:
    return hijack_record_path(hijack_id).with_suffix(".lock")


def timestamp_for(at: float | None = None) -> str:
    """Format an epoch timestamp as ISO-8601 in the configured timezone."""
    import time

    stamp = time.time() if at is None else at
    return datetime.fromtimestamp(stamp, tz=get_timezone()).isoformat()


def new_requested_record(
    *,
    hijack_id: str,
    agent_name: str,
    artifacts_dir: str,
    pid: int | None = None,
    process_identity_token: str | None = None,
    project_file: str | None = None,
    workspace_num: int | None = None,
    workspace_dir: str | None = None,
    expected_claim_owner_pid: int | None = None,
    session: str | None = None,
    host: str | None = None,
    model_alias: str | None = None,
    model_alias_trail: list[str] | None = None,
    model_origin: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    target_key: str | None = None,
    scope: str | None = None,
    restart_id: str | None = None,
    interrupted_turn: Mapping[str, Any] | None = None,
    at: str | None = None,
) -> dict[str, Any]:
    """Return a v1 wire dict in ``requested`` ready for exclusive create.

    *restart_id* makes this the hold of that restart instead of a person's
    hijack. *interrupted_turn* then says what the turn was doing, read before
    anything stops it: ``AgentHijackInterruptedTurnWire`` names the fields.
    """
    stamp = at or timestamp_for()
    return {
        "schema_version": agent_hijack_wire_schema_version(),
        "hijack_id": hijack_id,
        "agent_name": agent_name,
        "artifacts_dir": artifacts_dir,
        "session": session,
        "host": host,
        "pid": pid,
        "process_identity_token": process_identity_token,
        "project_file": project_file,
        "workspace_num": workspace_num,
        "workspace_dir": workspace_dir,
        "expected_claim_owner_pid": expected_claim_owner_pid,
        "prior_pin_state": None,
        "model_alias": model_alias,
        "model_alias_trail": list(model_alias_trail or ()),
        "model_origin": model_origin,
        "provider": provider,
        "model": model,
        "effort": effort,
        "run_duration_seconds": None,
        "last_tool": None,
        "last_tool_age_seconds": None,
        "repo_diffs": [],
        "snapshots": [],
        "stale_lock_files": [],
        "survivor_pids": [],
        "state": "requested",
        "revision": 0,
        "hijacked_at": stamp,
        "updated_at": stamp,
        "resolution_action": None,
        "resolution_origin_state": None,
        "reserved_successor_name": None,
        "concrete_target_model": None,
        "model_changed": None,
        "resolver_pid": None,
        "resolver_process_identity_token": None,
        "launch_identity": None,
        "admission_request_id": None,
        "admission_identity": None,
        "launch_stage": None,
        "successor_pid": None,
        "successor_process_identity_token": None,
        "successor_artifacts_dir": None,
        "inheritance_acknowledged": None,
        "target_key": target_key or "",
        "scope": scope,
        "error": None,
        "acknowledged": False,
        "latched_at": None,
        "applied_at": None,
        "boundary": None,
        "boundary_outcome": None,
        "suppressed_followup": None,
        "forced": False,
        "owner_pid": None,
        "owner_identity": None,
        "origin": "person" if restart_id is None else "reboot",
        "restart_id": restart_id,
        "interrupted_turn": None if interrupted_turn is None else {**interrupted_turn},
        "save_result": None,
    }


def read_hijack_record_payload(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    hijack_id = payload.get("hijack_id")
    if not isinstance(hijack_id, str) or not hijack_id:
        return None
    return payload


def load_record(hijack_id: str) -> dict[str, Any] | None:
    """Load one record from the active dir, then ``settled/``."""
    payload = read_hijack_record_payload(hijack_record_path(hijack_id))
    if payload is not None:
        return payload
    return read_hijack_record_payload(hijack_record_path(hijack_id, settled=True))


def create_record(record: dict[str, Any]) -> dict[str, Any]:
    """Exclusively create one hijack record.

    Raises ``FileExistsError``, or ``ValueError`` if the record cannot say
    whose hold it is.
    """
    problem = agent_hijack_provenance(record)["problem"]
    if problem:
        raise ValueError(f"unusable hijack record: {problem}")
    hijack_id = str(record["hijack_id"])
    path = hijack_record_path(hijack_id)
    atomic_write_json(path, record, exclusive=True)
    return dict(record)


def withdraw_requested_locked(record: dict[str, Any]) -> None:
    """Undo ``create_record`` and its reservation, as if nothing had been asked.

    Only for a hijack that did not tell its target to stop yet. The caller holds
    ``target_index_lock_path``.
    """
    hijack_id = str(record["hijack_id"])
    path = hijack_record_path(hijack_id)
    with acquire_hijack_lock(
        "record", hijack_record_lock_path(hijack_id), timeout=10.0
    ):
        if read_hijack_record_payload(path) != record or record["state"] != "requested":
            raise HijackLedgerConflict(f"hijack record {hijack_id} has moved on")
        path.unlink()
    release_target_slot_locked(str(record.get("target_key") or ""), hijack_id)


def _move_to_settled(hijack_id: str) -> None:
    active = hijack_record_path(hijack_id)
    settled = hijack_record_path(hijack_id, settled=True)
    settled.parent.mkdir(parents=True, exist_ok=True)
    current: dict[str, Any] | None = None
    try:
        current = read_hijack_record_payload(active)
    except Exception:
        current = None
    try:
        os_replace = active.replace
        os_replace(settled)
    except FileNotFoundError:
        return
    try:
        hijack_record_lock_path(hijack_id).unlink(missing_ok=True)
    except OSError:
        pass
    if isinstance(current, dict):
        try:
            _release_target_index_if_owner(current)
        except Exception:
            pass


def merge_record_fields(
    hijack_id: str, fields: dict[str, Any]
) -> dict[str, Any] | None:
    """Best-effort merge of non-state fields without a revision bump."""
    path = hijack_record_path(hijack_id)
    try:
        with acquire_hijack_lock(
            "record", hijack_record_lock_path(hijack_id), timeout=10.0
        ):
            current = read_hijack_record_payload(path)
            if current is None:
                return None
            current.update(fields)
            atomic_write_json(path, current)
            return dict(current)
    except Exception:
        return None


def cas_advance_record(
    record: dict[str, Any],
    event: dict[str, Any],
) -> dict[str, Any]:
    """CAS-advance *record* through the core state machine under a file lock.

    Re-reads the on-disk payload and refuses when ``revision`` no longer
    matches, so concurrent writers yield exactly one winner.
    """
    hijack_id = str(record["hijack_id"])
    try:
        with acquire_hijack_lock(
            "record", hijack_record_lock_path(hijack_id), timeout=10.0
        ):
            return cas_advance_record_locked(record, event)
    except HijackLedgerConflict:
        raise
    except FileNotFoundError as exc:
        raise HijackLedgerConflict(
            f"hijack record {hijack_id} disappeared during CAS"
        ) from exc


def cas_advance_record_locked(
    record: dict[str, Any],
    event: dict[str, Any],
) -> dict[str, Any]:
    """Advance under an already held record lock, e.g. alongside a claim check."""
    hijack_id = str(record["hijack_id"])
    expected_revision = int(record["revision"])
    path = hijack_record_path(hijack_id)
    event_payload = dict(event)
    event_payload.setdefault("at", timestamp_for())
    current = read_hijack_record_payload(path)
    if current is None:
        raise HijackLedgerConflict(f"hijack record {hijack_id} disappeared during CAS")
    if int(current.get("revision", -1)) != expected_revision:
        raise HijackLedgerConflict(
            f"hijack record {hijack_id} revision "
            f"{current.get('revision')} != {expected_revision}"
        )
    advanced = advance_agent_hijack_record(current, event_payload)
    atomic_write_json(path, advanced)
    if advanced.get("state") in TERMINAL_STATES:
        _move_to_settled(hijack_id)
    return dict(advanced)


def list_active_records() -> list[dict[str, Any]]:
    """Load every active (unsettled) record, newest mtime first."""

    def modified_at(path: Path) -> float:
        # A record that settles right now moves away. The others still count.
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0

    directory = _hijack_ledger_root()
    try:
        paths = sorted(directory.glob("*.json"), key=modified_at, reverse=True)
    except OSError:
        return []
    records: list[dict[str, Any]] = []
    for path in paths:
        if path.name.endswith(".lock"):
            continue
        payload = read_hijack_record_payload(path)
        if payload is not None:
            records.append(payload)
    return records


def require_active_records() -> list[dict[str, Any]]:
    """Load every active record, or raise if one of them cannot be read.

    For a caller that would undo a hijack if it missed one. Raises ``OSError``
    or ``ValueError``.
    """
    try:
        paths = sorted(_hijack_ledger_root().iterdir())
    except FileNotFoundError:
        return []
    records = []
    for path in paths:
        if path.suffix != ".json":
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            # It settled right now.
            continue
        # Other bookkeeping of hijacks lies beside the records.
        if isinstance(payload, dict) and payload.get("hijack_id"):
            records.append(payload)
    return records


def list_recoverable_records() -> list[dict[str, Any]]:
    """Load every record whose hijacked run can still be recovered.

    That is every active record plus settled ``expired`` holds: an expired
    hold has released its workspace claim but still offers Restart, Edit,
    View, and Dismiss, which read the hijacked run's artifacts directory.
    """
    records = list_active_records()
    try:
        settled_paths = tuple(_hijack_settled_dir().glob("*.json"))
    except OSError:
        return records
    for path in settled_paths:
        payload = read_hijack_record_payload(path)
        if payload is not None and payload.get("state") == "expired":
            records.append(payload)
    return records


def load_record_by_artifacts_dir(artifacts_dir: str) -> dict[str, Any] | None:
    """Return the active record whose ``artifacts_dir`` matches, if any."""
    wanted = str(artifacts_dir)
    for record in list_active_records():
        if str(record.get("artifacts_dir") or "") == wanted:
            return record
    return None


def load_record_by_agent_name(agent_name: str) -> dict[str, Any] | None:
    """Return the newest active record for *agent_name*, if any."""
    wanted = str(agent_name)
    for record in list_active_records():
        if str(record.get("agent_name") or "") == wanted:
            return record
    return None


def load_record_by_workspace(
    project_file: str, workspace_num: int
) -> dict[str, Any] | None:
    """Return the active record for ``(project_file, workspace_num)``."""
    wanted_project = str(project_file)
    wanted_workspace = int(workspace_num)
    for record in list_active_records():
        if str(record.get("project_file") or "") != wanted_project:
            continue
        raw_workspace = record.get("workspace_num")
        try:
            record_workspace = int(raw_workspace)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if record_workspace == wanted_workspace:
            return record
    return None


def mark_stopping_if_requested(artifacts_dir: str | None) -> dict[str, Any] | None:
    """Move the matching record from ``requested`` to ``stopping``.

    The runner never writes ``held``; evidence is the orchestrator's job.
    Missing records and already-advanced states are no-ops.
    """
    if not artifacts_dir:
        return None
    record = load_record_by_artifacts_dir(artifacts_dir)
    if record is None or record.get("state") != "requested":
        return record
    try:
        return cas_advance_record(record, {"event": HIJACK_EVENT_BEGIN_STOP})
    except HijackLedgerConflict:
        return load_record_by_artifacts_dir(artifacts_dir)


__all__ = [
    "HIJACK_EVENT_ABANDON_STOP",
    "HIJACK_EVENT_BEGIN_STOP",
    "HIJACK_EVENT_LATCH",
    "HIJACK_EVENT_APPLY_LATCH",
    "HIJACK_EVENT_CANCEL_LATCH",
    "HIJACK_EVENT_MOOT_LATCH",
    "HIJACK_EVENT_RETRY_STOP",
    "HIJACK_EVENT_STOP_BLOCKED",
    "HIJACK_SCOPE_GATE",
    "HIJACK_SCOPE_LLM",
    "HIJACK_SCOPE_MONITOR",
    "HIJACK_SCOPE_PROCESSLESS",
    "HIJACK_STOP_BLOCKED",
    "HIJACK_LATCHED",
    "HIJACK_CANCELLED",
    "HijackLedgerConflict",
    "TARGET_INDEX_DIRNAME",
    "TERMINAL_STATES",
    "cas_advance_record",
    "cas_advance_record_locked",
    "claim_target_slot",
    "claim_target_slot_locked",
    "create_record",
    "find_active_record_by_target_key",
    "hijack_record_lock_path",
    "hijack_record_path",
    "list_active_records",
    "load_record",
    "load_record_by_agent_name",
    "load_record_by_artifacts_dir",
    "load_record_by_workspace",
    "mark_stopping_if_requested",
    "merge_record_fields",
    "new_requested_record",
    "read_hijack_record_payload",
    "release_target_slot",
    "release_target_slot_locked",
    "require_active_records",
    "target_index_lock_path",
    "target_is_reserved",
    "target_key_for",
    "timestamp_for",
    "withdraw_requested_locked",
]
