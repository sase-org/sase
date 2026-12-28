"""Durable user-kill intent markers and recorded agent identity reads."""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any

from sase.agent._user_kill_types import (
    USER_KILL_INTENT_MARKER,
    AgentTerminationResult,
)
from sase.agent.hijack_provenance import provenance_fields
from sase.agent.process_tree import process_is_running
from sase.core.process_identity import (
    pid_is_thread,
    process_identity_matches,
    process_identity_token,
)

log = logging.getLogger(__name__)

_SCRATCH_KEY_META_FIELD = "launch_scratch_key"

#: ``mode`` of the marker that a canceled bead's stop writes.
_BEAD_CANCEL_MODE = "bead_cancel"

#: Why a turn that such a stop reached cannot be taken over any more.
BEING_STOPPED = "its bead was canceled and SASE is stopping it"


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def user_kill_intent_path(artifacts_dir: str | Path) -> Path:
    return Path(artifacts_dir) / USER_KILL_INTENT_MARKER


def write_user_kill_intent(
    artifacts_dir: str | Path | None,
    *,
    pid: int,
    source: str,
    reason: str | None = None,
    timestamp: float | None = None,
    mode: str | None = None,
    hijack_id: str | None = None,
    custody_pid: int | None = None,
    bead_cancel: Mapping[str, Any] | None = None,
    provenance: Mapping[str, Any] | None = None,
) -> Path | None:
    """Persist explicit user-kill intent before signalling an agent.

    ``mode="hijack"`` plus ``hijack_id`` marks a keep-work stop. *provenance*
    is then its hijack record, which says who asked for it. *bead_cancel* says
    which canceled bead stops which process. Markers without ``mode`` still
    read as plain kills. Returns ``None`` if the request could not be saved.
    """
    if artifacts_dir is None:
        return None
    marker_path = user_kill_intent_path(artifacts_dir)
    marker_data: dict[str, Any] = {
        "schema_version": 1,
        "timestamp": time.time() if timestamp is None else timestamp,
        "pid": pid,
        "source": source,
    }
    if reason:
        marker_data["reason"] = reason
    if mode:
        marker_data["mode"] = mode
    if hijack_id:
        marker_data["hijack_id"] = hijack_id
    if provenance is not None:
        marker_data.update(provenance_fields(provenance))
    if (
        isinstance(custody_pid, int)
        and not isinstance(custody_pid, bool)
        and custody_pid > 1
    ):
        marker_data["custody_pid"] = custody_pid
    if bead_cancel is not None:
        marker_data.update(bead_cancel, mode=_BEAD_CANCEL_MODE)
    try:
        _atomic_write_json(marker_path, marker_data)
    except OSError as exc:
        log.warning("Could not save the stop request for pid %s: %s", pid, exc)
        return None
    return marker_path


def _read_user_kill_intent(artifacts_dir: str | Path) -> dict[str, Any] | None:
    """Read the durable user-kill intent marker without deleting it."""
    try:
        with open(user_kill_intent_path(artifacts_dir), encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    return data if isinstance(data, dict) else None


def has_user_kill_intent(artifacts_dir: str | Path) -> bool:
    return _read_user_kill_intent(artifacts_dir) is not None


def user_kill_intent_source(artifacts_dir: str | Path) -> str | None:
    """Return who saved the stop request in *artifacts_dir*, if there is one."""
    source = (_read_user_kill_intent(artifacts_dir) or {}).get("source")
    return source if isinstance(source, str) else None


def has_reboot_stop(artifacts_dir: str | Path) -> bool:
    """A planned pause won the turn's finish boundary before the signal."""
    marker = _read_user_kill_intent(artifacts_dir)
    return bool(
        marker
        and marker.get("mode") == "hijack"
        and marker.get("origin") == "reboot"
        and marker.get("restart_id")
        and marker.get("hijack_id")
    )


def has_hijack_intent(artifacts_dir: str | Path | None) -> bool:
    """Return whether the user-kill marker records hijack mode."""
    if artifacts_dir is None:
        return False
    marker = _read_user_kill_intent(artifacts_dir)
    return marker is not None and marker.get("mode") == "hijack"


def hijack_intent_id(artifacts_dir: str | Path | None) -> str | None:
    """Return the hijack id from a hijack-mode intent marker, if present."""
    if artifacts_dir is None:
        return None
    marker = _read_user_kill_intent(artifacts_dir)
    if marker is None or marker.get("mode") != "hijack":
        return None
    hijack_id = marker.get("hijack_id")
    return hijack_id if isinstance(hijack_id, str) and hijack_id else None


def hijack_intent_custody_pid(artifacts_dir: str | Path | None) -> int | None:
    """Return the recorded recovery custodian PID for a hijack intent."""
    if artifacts_dir is None:
        return None
    marker = _read_user_kill_intent(artifacts_dir)
    if marker is None or marker.get("mode") != "hijack":
        return None
    pid = marker.get("custody_pid")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 1:
        return None
    return pid


def bead_cancel_intent(artifacts_dir: str | Path | None) -> dict[str, Any] | None:
    """Return the marker that a canceled bead's stop left for a turn, if any."""
    marker = None if artifacts_dir is None else _read_user_kill_intent(artifacts_dir)
    if marker is None or marker.get("mode") != _BEAD_CANCEL_MODE:
        return None
    return marker


def own_bead_cancel_intent(artifacts_dir: str | Path | None) -> dict[str, Any] | None:
    """Return :func:`bead_cancel_intent` if it stops the calling process.

    A directory can outlive the process that a stop was meant for.
    """
    marker = bead_cancel_intent(artifacts_dir)
    pid = os.getpid()
    if marker is None or marker.get("pid") != pid:
        return None
    identity = process_identity_token(pid)
    return marker if marker.get("process_identity") in (identity, None) else None


def bead_cancel_stops(artifacts_dir: str | Path | None, pid: int | None) -> bool:
    """Return whether a canceled bead's stop already went out to process *pid*."""
    marker = bead_cancel_intent(artifacts_dir)
    return marker is not None and pid is not None and marker.get("pid") == pid


def pending_hijack_recovery(artifacts_dir: str | Path | None) -> dict[str, Any]:
    """Return the ``done.json`` recovery object for a hijack settlement."""
    intent = None if artifacts_dir is None else _read_user_kill_intent(artifacts_dir)
    return {
        "state": "pending",
        "kind": "hijack",
        "hijack_id": hijack_intent_id(artifacts_dir),
        **provenance_fields(intent or {}),
    }


def ensure_user_kill_intent(
    artifacts_dir: str | Path | None,
    *,
    pid: int,
    source: str,
    reason: str | None = None,
    mode: str | None = None,
    hijack_id: str | None = None,
) -> Path | None:
    """Return the intent marker path, writing one only when none exists yet.

    The durable stage usually finds the marker the interactive stage wrote and
    must not overwrite its timestamp or source; a dismissal safety net finds
    none and records the user's intent itself so the runner classifies the
    signal as a user kill.
    """
    if artifacts_dir is None:
        return None
    if has_user_kill_intent(artifacts_dir):
        return user_kill_intent_path(artifacts_dir)
    return write_user_kill_intent(
        artifacts_dir,
        pid=pid,
        source=source,
        reason=reason,
        mode=mode,
        hijack_id=hijack_id,
    )


def record_user_kill_result(
    marker_path: str | Path | None, result: AgentTerminationResult
) -> None:
    if marker_path is None:
        return
    path = Path(marker_path)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data["result"] = asdict(result)
    data["result_timestamp"] = time.time()
    try:
        _atomic_write_json(path, data)
    except OSError:
        pass


def read_recorded_process_tree(artifacts_dir: str | Path | None) -> dict[int, str]:
    """Return the processes that a stop saw before its first signal, by PID.

    A child in a session of its own cannot be traced to its runner any more
    once that is gone. Each PID comes with its identity.
    """
    marker = bead_cancel_intent(artifacts_dir) or {}
    recorded = marker.get("process_tree")
    if not isinstance(recorded, Mapping):
        return {}
    return {
        int(pid): identity
        for pid, identity in recorded.items()
        if pid.isdecimal() and isinstance(identity, str) and identity
    }


def confirm_bead_cancel_intent(artifacts_dir: str | Path) -> None:
    """Record that a canceled bead's stop is done with its turn.

    Raises ``OSError`` when that fails. Until then, every look at the turn says
    that its stop still has to be finished.
    """
    marker = bead_cancel_intent(artifacts_dir)
    if marker is not None:
        marker["confirmed_at"] = time.time()
        _atomic_write_json(user_kill_intent_path(artifacts_dir), marker)


def withdraw_bead_cancel_intent(artifacts_dir: str | Path) -> None:
    """Forget a canceled bead's stop that reached nobody."""
    if bead_cancel_intent(artifacts_dir) is not None:
        user_kill_intent_path(artifacts_dir).unlink(missing_ok=True)


def _read_agent_meta_field(artifacts_dir: str | Path | None, field: str) -> object:
    if artifacts_dir is None:
        return None
    for marker_name in ("agent_meta.json", "running.json"):
        try:
            with open(Path(artifacts_dir) / marker_name, encoding="utf-8") as f:
                data = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            continue
        if isinstance(data, dict) and field in data:
            return data.get(field)
    return None


def _read_recorded_process_identity(
    artifacts_dir: str | Path | None,
) -> object | None:
    return _read_agent_meta_field(artifacts_dir, "process_identity")


def read_recorded_scratch_key(artifacts_dir: str | Path | None) -> str | None:
    value = _read_agent_meta_field(artifacts_dir, _SCRATCH_KEY_META_FIELD)
    return value if isinstance(value, str) and value else None


def target_identity_is_verified(
    pid: int,
    *,
    artifacts_dir: str | Path | None,
) -> bool:
    if pid_is_thread(pid):
        return False
    recorded = _read_recorded_process_identity(artifacts_dir)
    if recorded is None:
        # A monitor records its supervisor under its own name.
        recorded = _read_agent_meta_field(artifacts_dir, "monitor_supervisor_identity")
    if process_identity_matches(pid, recorded):
        return True
    # A gate member's ``process_identity`` follows its running option command;
    # its decision run is recorded separately and is just as much the gate's.
    decision = _read_agent_meta_field(artifacts_dir, "gate_decision_identity")
    return (
        _read_agent_meta_field(artifacts_dir, "gate_decision_pid") == pid
        and isinstance(decision, str)
        and ":" in decision
        and process_identity_token(pid) == decision
    )


def live_verified_agent_pid(pid: int, *, artifacts_dir: str | Path | None) -> bool:
    """Whether *pid* is running and provably the process the agent recorded.

    Stricter than the identity check a user-requested kill applies: evidence
    that is missing or unreadable counts as *not* verified, because callers use
    this to decide whether to signal a pid nobody explicitly asked to kill.
    """
    recorded = _read_recorded_process_identity(artifacts_dir)
    if not isinstance(recorded, str) or ":" not in recorded:
        return False
    if pid_is_thread(pid) or not process_is_running(pid):
        return False
    return process_identity_token(pid) == recorded


__all__ = [
    "BEING_STOPPED",
    "bead_cancel_intent",
    "bead_cancel_stops",
    "confirm_bead_cancel_intent",
    "ensure_user_kill_intent",
    "has_hijack_intent",
    "has_reboot_stop",
    "has_user_kill_intent",
    "hijack_intent_id",
    "hijack_intent_custody_pid",
    "live_verified_agent_pid",
    "own_bead_cancel_intent",
    "pending_hijack_recovery",
    "read_recorded_process_tree",
    "read_recorded_scratch_key",
    "record_user_kill_result",
    "target_identity_is_verified",
    "user_kill_intent_path",
    "user_kill_intent_source",
    "withdraw_bead_cancel_intent",
    "write_user_kill_intent",
]
