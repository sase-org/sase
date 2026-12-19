"""Storage schema, serialization, and atomic I/O for relaunch bead holds."""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

RELAUNCH_HOLD_SCHEMA_VERSION = 1
EDIT_HOLD_TTL_SECONDS = 1800.0
LAUNCH_HOLD_TTL_SECONDS = 300.0
SETTLE_HOLD_TTL_SECONDS = 90.0
CANCEL_GRACE_TTL_SECONDS = 120.0

HoldPhase = Literal["editing", "launching", "settling"]
HOLD_PHASES = ("editing", "launching", "settling")
_HOLD_DIRNAME = "relaunch_bead_holds"


@dataclass(frozen=True, slots=True)
class RelaunchHoldTarget:
    """One bead held by a relaunch operation."""

    project: str
    bead_id: str
    phase: HoldPhase = "editing"
    expires_at: float = 0.0
    launch_id: str | None = None
    launch_proc_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RelaunchHoldRecord:
    """One operation's durable hold file."""

    operation_id: str
    tui_pid: int
    tui_process_identity: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0
    targets: tuple[RelaunchHoldTarget, ...] = ()
    schema_version: int = RELAUNCH_HOLD_SCHEMA_VERSION


def holds_dir() -> Path:
    from sase.core.paths import sase_home

    return sase_home() / _HOLD_DIRNAME


def _hold_path(operation_id: str) -> Path | None:
    if not isinstance(operation_id, str) or not operation_id.strip():
        return None
    candidate = operation_id.strip()
    if (
        candidate in {".", ".."}
        or "/" in candidate
        or "\\" in candidate
        or "\x00" in candidate
        or candidate.startswith(".")
    ):
        return None
    return holds_dir() / f"{candidate}.json"


def now_or(moment: float | None) -> float:
    return float(moment) if moment is not None else time.time()


def clean_str(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def clean_str_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, Iterable) or isinstance(value, (str, bytes, dict)):
        return ()
    cleaned: list[str] = []
    try:
        for item in value:
            text = clean_str(item)
            if text is not None and text not in cleaned:
                cleaned.append(text)
    except Exception:  # noqa: BLE001 - malformed iterables are ignored.
        return ()
    return tuple(cleaned)


def _target_from_dict(raw: object) -> RelaunchHoldTarget | None:
    if not isinstance(raw, dict):
        return None
    project = clean_str(raw.get("project"))
    bead_id = clean_str(raw.get("bead_id"))
    if project is None or bead_id is None:
        return None
    phase = raw.get("phase")
    if phase not in HOLD_PHASES:
        return None
    try:
        expires_at = float(raw.get("expires_at", 0.0))
    except (TypeError, ValueError):
        return None
    launch_id = clean_str(raw.get("launch_id"))
    proc_ids = clean_str_tuple(raw.get("launch_proc_ids"))
    return RelaunchHoldTarget(
        project=project,
        bead_id=bead_id,
        phase=phase,  # type: ignore[arg-type]
        expires_at=expires_at,
        launch_id=launch_id,
        launch_proc_ids=proc_ids,
    )


def _target_to_dict(target: RelaunchHoldTarget) -> dict[str, Any]:
    return {
        "project": target.project,
        "bead_id": target.bead_id,
        "phase": target.phase,
        "expires_at": float(target.expires_at),
        "launch_id": target.launch_id,
        "launch_proc_ids": list(target.launch_proc_ids),
    }


def record_from_dict(raw: object, operation_id: str) -> RelaunchHoldRecord | None:
    if not isinstance(raw, dict):
        return None
    try:
        tui_pid = int(raw.get("tui_pid", 0))
    except (TypeError, ValueError):
        return None
    if isinstance(tui_pid, bool) or tui_pid <= 0:
        return None
    identity = raw.get("tui_process_identity")
    try:
        created_at = float(raw.get("created_at", 0.0))
    except (TypeError, ValueError):
        created_at = 0.0
    try:
        updated_at = float(raw.get("updated_at", 0.0))
    except (TypeError, ValueError):
        updated_at = 0.0
    raw_targets = raw.get("targets")
    targets: list[RelaunchHoldTarget] = []
    if isinstance(raw_targets, list):
        for entry in raw_targets:
            parsed = _target_from_dict(entry)
            if parsed is not None:
                targets.append(parsed)
    try:
        schema_version = int(raw.get("schema_version", RELAUNCH_HOLD_SCHEMA_VERSION))
    except (TypeError, ValueError):
        schema_version = RELAUNCH_HOLD_SCHEMA_VERSION
    return RelaunchHoldRecord(
        operation_id=operation_id,
        tui_pid=tui_pid,
        tui_process_identity=identity if isinstance(identity, str) else "",
        created_at=created_at,
        updated_at=updated_at,
        targets=tuple(targets),
        schema_version=schema_version,
    )


def _record_to_dict(record: RelaunchHoldRecord) -> dict[str, Any]:
    return {
        "schema_version": int(record.schema_version),
        "operation_id": record.operation_id,
        "tui_pid": int(record.tui_pid),
        "tui_process_identity": record.tui_process_identity,
        "created_at": float(record.created_at),
        "updated_at": float(record.updated_at),
        "targets": [_target_to_dict(target) for target in record.targets],
    }


def read_record(operation_id: str) -> RelaunchHoldRecord | None:
    path = _hold_path(operation_id)
    if path is None:
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    return record_from_dict(raw, operation_id.strip())


def write_record(record: RelaunchHoldRecord) -> bool:
    path = _hold_path(record.operation_id)
    if path is None:
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
        try:
            with open(tmp_path, "w", encoding="utf-8") as stream:
                json.dump(_record_to_dict(record), stream, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp_path, path)
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    except OSError:
        return False
    return True


def remove_record(operation_id: str) -> None:
    path = _hold_path(operation_id)
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def current_tui_identity() -> tuple[int, str]:
    pid = os.getpid()
    try:
        from sase.core.process_identity import process_identity_token

        identity = process_identity_token(pid)
    except Exception:  # noqa: BLE001 - hold metadata is best-effort.
        identity = ""
    return pid, identity if isinstance(identity, str) else ""
