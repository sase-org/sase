"""Shared public helpers for the private monitor proc adapter modules."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sase.procs.models import Proc, ProcObservedSettlementOutcome

from .models import MonitorState
from .output import OutputCapture


def monitor_state_from_reason(reason: str, *, status: str) -> MonitorState:
    if reason == "stop" or status == "killed":
        return "stopped"
    if reason in {"total-timeout", "idle-timeout"}:
        return "timeout"
    if reason in {"reboot", "supervisor-loss"}:
        return "lost"
    if status == "success" or reason == "success":
        return "completed"
    return "failed"


def capture_from_log(path: str | Path) -> OutputCapture:
    """Rebuild a bounded output view from the authoritative log file."""
    capture = OutputCapture()
    if not path:
        return capture
    output_path = Path(path)
    for candidate in (output_path.with_name(f"{output_path.name}.1"), output_path):
        try:
            data = candidate.read_bytes()
        except OSError:
            continue
        if data:
            capture.append_bytes(data)
    return capture


def elapsed_seconds(
    proc: Proc | None,
    *,
    ended_at: str | None = None,
) -> float | None:
    if proc is None:
        return None
    start = _parse_timestamp(proc.started_at or proc.created_at)
    end = _parse_timestamp(ended_at or proc.finished_at or proc.settled_at)
    if start is None:
        return None
    if end is None:
        end = datetime.now(UTC)
    return max(0.0, (end - start).total_seconds())


def command_ended_at(
    state: dict[str, Any], *, meta: dict[str, Any], proc: Proc | None
) -> str:
    """Return the frozen command-end time so result identity stays stable."""
    outcome = (
        ProcObservedSettlementOutcome.from_dict(proc.settlement_outcome)
        if proc is not None
        else None
    )
    for candidate in (
        state.get("command_ended_at"),
        None if outcome is None else outcome.command_ended_at,
        meta.get("stopped_at"),
        None if proc is None else proc.settling_started_at,
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return utc_now_iso()


def _parse_timestamp(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def read_meta(artifacts_dir: str, monitor_id: object = None) -> dict[str, Any]:
    """Read a current member. Never let cached metadata authorize publication."""
    path = os.path.join(artifacts_dir, "agent_meta.json")
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (FileNotFoundError, NotADirectoryError, json.JSONDecodeError, UnicodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    current = data.get("monitor_id")
    if not isinstance(current, str) or not current.strip():
        return {}
    if monitor_id is not None and current != monitor_id:
        return {}
    if data.get("proc_id") not in (None, current):
        return {}
    try:
        with open(os.path.join(artifacts_dir, "done.json"), encoding="utf-8") as handle:
            done = json.load(handle)
    except (FileNotFoundError, NotADirectoryError, json.JSONDecodeError, UnicodeError):
        done = None
    if isinstance(done, dict) and any(
        done.get(key) not in (None, current) for key in ("monitor_id", "proc_id")
    ):
        return {}
    return data


class _MemberGone(FileNotFoundError):
    """The artifact path no longer belongs to this monitor."""


def require_member(artifacts_dir: str, monitor_id: object) -> dict[str, Any]:
    meta = read_meta(artifacts_dir, monitor_id)
    if not meta:
        raise _MemberGone(artifacts_dir)
    return meta


@contextmanager
def member_publication(artifacts_dir: str, monitor_id: object) -> Iterator[None]:
    """Translate concurrent removal only. Errors on an intact member must retry."""
    try:
        yield
    except (FileNotFoundError, NotADirectoryError):
        if read_meta(artifacts_dir, monitor_id):
            raise


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()
