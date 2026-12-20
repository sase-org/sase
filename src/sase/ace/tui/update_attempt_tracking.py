"""Map update-lane procs to durable journal attempts.

``update_attempt_for`` is pure and safe on the UI thread. The settle helper
wraps the blocking journal write, so callers must run it off the UI thread
(in a session-worker body or a dedicated settle worker).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sase.ace._update_attempts_model import UpdateAttempt, new_update_attempt
from sase.ace.update_attempts import (
    UpdateAttemptsView,
    settle_update_attempt,
)

from ._proc_observer_models import ObservedProc, is_update_row
from .actions._proc_action_types import TrackedProcResult

if TYPE_CHECKING:
    from .update_stopwatch import RunningUpdate


def _epoch_seconds(proc_info: ObservedProc) -> float:
    """Return *proc_info* start as epoch seconds in the configured zone."""
    from sase.core.time import parse_local

    parsed = parse_local(proc_info.started_at)
    if parsed is not None:
        return parsed.timestamp()
    try:
        return float(proc_info.started_at.timestamp())
    except Exception:
        from sase.core.time import local_now

        return local_now().timestamp()


def _profile_for(proc_info: ObservedProc) -> str:
    """Return the history profile key for one observed row."""
    from sase.ace._update_runs_model import update_run_profile

    label = proc_info.label
    cl_name = proc_info.cl_name or ""
    profile = update_run_profile(proc_info.proc_type, cl_name, label)
    return profile


def update_attempt_for(proc_info: ObservedProc) -> UpdateAttempt | None:
    """Return a journal attempt for update-lane rows, else ``None``."""
    if not is_update_row(proc_info):
        return None
    return new_update_attempt(
        label=proc_info.label,
        proc_type=proc_info.proc_type,
        started_at=_epoch_seconds(proc_info),
        profile=_profile_for(proc_info),
    )


def running_update_for(proc_info: ObservedProc) -> RunningUpdate | None:
    """Return a stopwatch row for update-lane rows, else ``None``."""
    from .update_stopwatch import RunningUpdate

    if not is_update_row(proc_info):
        return None
    identity = proc_info.durable_proc_id or proc_info.proc_id
    return RunningUpdate(
        identity=identity,
        label=proc_info.label,
        profile=_profile_for(proc_info),
        stage="plan" if proc_info.proc_type == "update-preview" else "apply",
        started_at=_epoch_seconds(proc_info),
    )


def settle_update_attempt_for_result(
    attempt: UpdateAttempt,
    result: TrackedProcResult[Any],
    *,
    output: str | None,
) -> UpdateAttemptsView | None:
    """Settle *attempt* from a worker result; collisions never ran, so skip them."""
    if result.collision:
        return None
    return settle_update_attempt(
        attempt,
        success=result.success,
        error=result.error or result.message,
        output=output,
    )


__all__ = [
    "running_update_for",
    "settle_update_attempt_for_result",
    "update_attempt_for",
]
