"""Contract A machine-capacity file projection and atomic writer.

Turns a :class:`MachineCapacityReport` and its :class:`MachineCapacityView`
into the compact JSON payload written to ``<sase_home>/machine_capacity.json``
for the mobile gateway's ``GET /api/v1/capacity`` route.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.core.paths import sase_home
from sase.core.state_write_guard import best_effort_test_state_write_allowed

from ._capacity_view import (
    MachineCapacityView,
    capacity_view,
    default_agent_room,
)

MACHINE_CAPACITY_SCHEMA_VERSION = 1
_MACHINE_CAPACITY_FILENAME = "machine_capacity.json"
_STATE_WRITE_CATEGORY = "machine-capacity"
_UNKNOWN_SUMMARY = "Holder accounting unavailable — totals only"
_NULL_CAPACITY_STATES = frozenset({"blocked", "unknown"})


def machine_capacity_file_path() -> Path:
    """Return the path to ``<sase_home>/machine_capacity.json``."""
    return sase_home() / _MACHINE_CAPACITY_FILENAME


def machine_capacity_file_payload(
    report: Any,
    view: MachineCapacityView | None = None,
) -> dict[str, Any]:
    """Project *report* and its *view* into the Contract A JSON payload."""
    resolved_view = capacity_view(report) if view is None else view
    verdict = resolved_view.verdict
    state = verdict.tone if verdict is not None else "unknown"
    summary = verdict.title if verdict is not None else _UNKNOWN_SUMMARY

    free: float | None
    room: int | None
    if state in _NULL_CAPACITY_STATES:
        free = None
        room = None
    elif state == "full":
        free = 0.0
        room = 0
    elif state == "over":
        raw_free = float(resolved_view.free)
        free = 0.0 if raw_free == 0.0 else raw_free
        room = 0
    else:
        raw_free = float(resolved_view.free)
        free = 0.0 if raw_free == 0.0 else raw_free
        room = default_agent_room(raw_free)

    return {
        "schema_version": MACHINE_CAPACITY_SCHEMA_VERSION,
        "computed_at": float(report.computed_at),
        "state": state,
        "used": float(resolved_view.occupied),
        "limit": float(resolved_view.limit),
        "free": free,
        "room": room,
        "queued": len(resolved_view.queued),
        "summary": summary,
        "warnings": [],
    }


def write_machine_capacity_file(
    payload: Mapping[str, Any],
    *,
    path: Path | None = None,
) -> bool:
    """Atomically write *payload* to *path* with mode 0600.

    *path* defaults to ``machine_capacity.json``.

    Returns ``True`` when the file was replaced, or ``False`` when the
    test-state write guard refused a pytest write to the real ``~/.sase``.
    """
    target = machine_capacity_file_path() if path is None else path
    if not best_effort_test_state_write_allowed(target, category=_STATE_WRITE_CATEGORY):
        return False

    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, indent=2, allow_nan=False) + "\n"
    fd: int | None = None
    temp_path: Path | None = None
    try:
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{target.name}.",
            suffix=".tmp",
            dir=target.parent,
        )
        temp_path = Path(temp_name)
        os.fchmod(fd, 0o600)
        handle = os.fdopen(fd, "w", encoding="utf-8")
        fd = None
        with handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, target)
        temp_path = None
        return True
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if temp_path is not None:
            try:
                temp_path.unlink()
            except OSError:
                pass


__all__ = [
    "MACHINE_CAPACITY_SCHEMA_VERSION",
    "machine_capacity_file_path",
    "machine_capacity_file_payload",
    "write_machine_capacity_file",
]
