"""Stop one monitor for a bead note, and report what really happened.

The order matters: the note is already saved, then the request is, and only
then is anything signalled. Whoever settles the monitor finds the request and
starts the follow-up agent, even if this process dies in between.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sase.monitor_interrupt import (
    INTERRUPT_META_FIELD,
    MonitorInterrupt,
    save_interrupt,
    unconfirmed_stop_error,
    withdraw_interrupt,
)
from sase.monitor_state import MONITOR_HANDOFF_FOLLOWUP_OUTCOMES

from ._proc_adapter_helpers import read_meta
from .exact_stop import ExactMonitor, stop_exact_monitor
from .hijack_settlement import monitor_hijack_pending
from .identity import supervisor_is_alive
from .models import MonitorRecord

#: How long to wait, after the stop, for the monitor to say how it ended and
#: whether its agent started. The settlement carries on without the caller.
_ANSWER_WAIT_SECONDS = 30.0
_ANSWER_POLL_SECONDS = 0.1

InterruptStatus = Literal["stopped", "skipped", "finished", "unconfirmed", "refused"]


@dataclass(frozen=True, slots=True)
class InterruptResult:
    """What became of one interrupt.

    ``skipped`` means the command had not started and will not. ``finished``
    means it ended by itself first. ``refused`` means nothing was signalled.
    """

    status: InterruptStatus
    elapsed_seconds: float | None = None
    #: Whether the agent started again; ``None`` while that is undecided.
    agent_started: bool | None = None
    error: str | None = None


def interrupt_monitor(
    record: MonitorRecord, interrupt: MonitorInterrupt
) -> InterruptResult:
    """Stop *record* and have its agent start again because of *interrupt*."""
    from sase.agent.hijack.locks import acquire_monitor_lane_lock

    from .store import read_monitor_marker, stop_monitor

    # A settlement decides its follow-up under this lock. Holding it means the
    # request is either seen by that decision or refused here, never lost.
    with acquire_monitor_lane_lock(record.project_name, record.lane):
        current = read_monitor_marker(record.project_name, record.artifacts_dir)
        if current is None or current.monitor_id != record.monitor_id:
            return InterruptResult("refused", error="the monitor is gone")
        meta = read_meta(record.artifacts_dir, record.monitor_id)
        if current.is_terminal or meta.get("monitor_followup_outcome"):
            return _answer(meta)
        if monitor_hijack_pending(record.artifacts_dir, meta):
            return InterruptResult("refused", error="a hijack already holds it")
        save_interrupt(record.artifacts_dir, interrupt)
        if current.monitor_state == "staged":
            return InterruptResult("skipped")

    if supervisor_is_alive(current.pid, current.supervisor_identity):
        stop = stop_exact_monitor(
            ExactMonitor(
                monitor_id=current.monitor_id,
                project_name=current.project_name,
                artifacts_dir=current.artifacts_dir,
                timestamp=current.timestamp,
                pid=current.pid,
                supervisor_identity=current.supervisor_identity,
            )
        )
        if stop.identity_error and _still_running(record):
            withdraw_interrupt(record.artifacts_dir, interrupt)
            return InterruptResult("refused", error=stop.error)
    else:
        # Nothing is left to signal. Recovery stops the command's processes and
        # settles the monitor from the saved request.
        stop_monitor(current)
    return _wait_for_answer(record, current.started_at)


def _still_running(record: MonitorRecord) -> bool:
    from .store import read_monitor_marker

    current = read_monitor_marker(record.project_name, record.artifacts_dir)
    return (
        current is not None
        and current.monitor_state == "running"
        and supervisor_is_alive(current.pid, current.supervisor_identity)
    )


def _wait_for_answer(
    record: MonitorRecord, started_at: datetime | None
) -> InterruptResult:
    """Read the settlement's own account of the stop, which it writes first."""
    elapsed = (
        max(0.0, (datetime.now(started_at.tzinfo) - started_at).total_seconds())
        if started_at is not None
        else None
    )
    deadline = time.monotonic() + _ANSWER_WAIT_SECONDS
    while True:
        meta = read_meta(record.artifacts_dir, record.monitor_id)
        if (
            meta.get("monitor_followup_outcome")
            or meta.get("monitor_settled")
            or time.monotonic() >= deadline
        ):
            return _answer(meta, elapsed_seconds=elapsed)
        time.sleep(_ANSWER_POLL_SECONDS)


def _answer(
    meta: Mapping[str, Any], *, elapsed_seconds: float | None = None
) -> InterruptResult:
    unconfirmed = unconfirmed_stop_error(meta)
    if unconfirmed:
        return InterruptResult("unconfirmed", agent_started=False, error=unconfirmed)
    outcome = meta.get("monitor_followup_outcome")
    if not outcome and not meta.get("monitor_settled"):
        started = None
    else:
        started = outcome in MONITOR_HANDOFF_FOLLOWUP_OUTCOMES
    error = meta.get("monitor_followup_error")
    recorded = meta.get(INTERRUPT_META_FIELD)
    if not isinstance(recorded, Mapping) and started is None:
        return InterruptResult(
            "unconfirmed", error="its monitor has not reported that it stopped"
        )
    stopped = isinstance(recorded, Mapping) and recorded.get("stopped") is True
    return InterruptResult(
        "stopped" if stopped else "finished",
        elapsed_seconds=elapsed_seconds,
        agent_started=started,
        error=error if isinstance(error, str) and error else None,
    )


__all__ = ["InterruptResult", "InterruptStatus", "interrupt_monitor"]
