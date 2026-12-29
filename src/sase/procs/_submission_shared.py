"""Helpers shared by starting, stopping, and reconciling named procs."""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime

from .models import TERMINAL_PROC_STATUSES, Proc, ProcStopRequest
from .store import get_proc, request_proc_stop

POLL_SECONDS = 0.05


def save_stop_request(
    proc: Proc, *, requested_by: str | None, reason: str
) -> Exception | None:
    """Save who asked *proc* to stop; return why that failed, if it did."""
    try:
        request_proc_stop(
            ProcStopRequest(
                proc_id=proc.proc_id,
                requested_by=requested_by or default_reserved_by(),
                requested_at=utc_timestamp(),
                reason=reason,
            )
        )
    except Exception as exc:  # noqa: BLE001 - the caller decides what it means.
        return exc
    return None


def wait_for_terminal(proc_id: str, *, timeout: float) -> Proc | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = get_proc(proc_id)
        if current is not None and current.status in TERMINAL_PROC_STATUSES:
            return current
        time.sleep(POLL_SECONDS)
    current = get_proc(proc_id)
    if current is not None and current.status in TERMINAL_PROC_STATUSES:
        return current
    return None


def default_reserved_by() -> str:
    return (
        os.environ.get("SASE_AGENT")
        or os.environ.get("SASE_AGENT_NAME")
        or f"proc-service:{os.getpid()}"
    )


def utc_timestamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def one_line(value: object) -> str:
    return " ".join(str(value).splitlines()) or type(value).__name__
