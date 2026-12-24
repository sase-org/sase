"""Stop one exact monitor, or prove that nothing was signalled.

Hijack and bead-note interrupts both act on a monitor they looked up earlier.
By the time they stop it, its row may be stale or its PID recycled, so every
part of its identity is checked again here first.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .models import MonitorRecord


@dataclass(frozen=True, slots=True)
class ExactMonitor:
    """The durable identity of the monitor a caller means to stop."""

    monitor_id: str | None
    project_name: str
    artifacts_dir: str
    timestamp: str
    pid: int | None
    supervisor_identity: str | None = None


@dataclass(frozen=True, slots=True)
class _ExactMonitorStop:
    """Whether the exact monitor supervisor reached a proven terminal state."""

    success: bool
    survivors: tuple[int, ...] = ()
    error: str | None = None
    identity_error: bool = False
    monitor_record: MonitorRecord | None = None


def stop_current_monitor(record: MonitorRecord) -> _ExactMonitorStop:
    """Stop the monitor that *record* describes, which the caller just read.

    With its supervisor gone there is nobody to signal. Recovery then stops the
    command's processes and settles the monitor.
    """
    from .identity import supervisor_is_alive
    from .store import stop_monitor

    if supervisor_is_alive(record.pid, record.supervisor_identity):
        return stop_exact_monitor(
            ExactMonitor(
                monitor_id=record.monitor_id,
                project_name=record.project_name,
                artifacts_dir=record.artifacts_dir,
                timestamp=record.timestamp,
                pid=record.pid,
                supervisor_identity=record.supervisor_identity,
            )
        )
    stopped = stop_monitor(record)
    if stopped.monitor_state == "running":
        return _ExactMonitorStop(
            success=False,
            error="its supervisor is gone, but it could not be settled yet",
            monitor_record=stopped,
        )
    return _ExactMonitorStop(success=True, monitor_record=stopped)


def stop_exact_monitor(
    target: ExactMonitor, *, stopper: Callable[..., Any] | None = None
) -> _ExactMonitorStop:
    """Stop *target* through the canonical monitor adapter.

    Resolution uses the durable monitor ID and artifacts generation. The
    supervisor identity is checked again in ``stop_monitor`` immediately
    before the signal, so a stale index row or recycled PID cannot redirect
    the stop to another process. An ``identity_error`` means nothing was
    signalled, or that the monitor changed while it was stopping.
    """
    from .identity import process_identity
    from .store import (
        MonitorStopBlockedError,
        MonitorStopIdentityError,
        read_monitor_marker,
        stop_monitor,
    )

    current: MonitorRecord | None = None
    try:
        if not target.monitor_id:
            raise MonitorStopIdentityError("monitor target has no durable monitor ID")
        current = read_monitor_marker(target.project_name, target.artifacts_dir)
        if current is None:
            raise MonitorStopIdentityError("monitor markers could not be resolved")
        if not _same_monitor(current, target):
            raise MonitorStopIdentityError(
                "durable monitor ID, member, generation, or supervisor changed"
            )

        expected_identity = (
            target.supervisor_identity
            or current.supervisor_identity
            or (process_identity(current.pid) if current.pid is not None else "")
        )
        if not expected_identity:
            raise MonitorStopIdentityError(
                "monitor supervisor identity is unavailable; nothing was signalled"
            )
        if (
            current.supervisor_identity
            and current.supervisor_identity != expected_identity
        ):
            raise MonitorStopIdentityError(
                "monitor supervisor identity changed; nothing was signalled"
            )

        stopped = (stopper or stop_monitor)(
            current,
            expected_supervisor_identity=expected_identity,
            wait_for_supervisor_exit=True,
        )
    except MonitorStopBlockedError as exc:
        pid = current.pid if current is not None else target.pid
        return _ExactMonitorStop(
            success=False,
            survivors=(pid,) if pid is not None else (),
            error=str(exc),
            monitor_record=current,
        )
    except MonitorStopIdentityError as exc:
        return _ExactMonitorStop(success=False, error=str(exc), identity_error=True)
    except Exception as exc:  # noqa: BLE001 - monitor custody remains pinned.
        return _ExactMonitorStop(success=False, error=f"monitor stop failed: {exc}")
    if not _same_monitor(stopped, target):
        return _ExactMonitorStop(
            success=False,
            error="monitor identity changed while stopping; custody retained",
            identity_error=True,
            monitor_record=stopped,
        )
    if stopped.monitor_state == "running":
        pid = stopped.pid
        return _ExactMonitorStop(
            success=False,
            survivors=(pid,) if pid is not None else (),
            error="monitor command or supervisor remained running after stop",
            monitor_record=stopped,
        )
    return _ExactMonitorStop(success=True, monitor_record=stopped)


def _same_monitor(record: MonitorRecord, target: ExactMonitor) -> bool:
    return (
        record.monitor_id == target.monitor_id
        and record.artifacts_dir == target.artifacts_dir
        and record.timestamp == target.timestamp
        and record.pid == target.pid
    )


__all__ = ["ExactMonitor", "stop_current_monitor", "stop_exact_monitor"]
