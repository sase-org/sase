"""Deliberate stops of named procs."""

from __future__ import annotations

import logging
import os
import signal
import time

from ._submission_reconcile import reconcile_named_proc
from ._submission_shared import (
    POLL_SECONDS,
    one_line,
    save_stop_request,
    wait_for_terminal,
)
from .identity import supervisor_from_previous_boot, supervisor_is_alive
from .models import TERMINAL_PROC_STATUSES, Proc
from .settlement import observed_command_has_exited
from .spawn import DetachedSupervisor, terminate_supervisor
from .store import get_proc

log = logging.getLogger(__name__)

_STOP_WAIT_SECONDS = 15.0


class ProcControlError(RuntimeError):
    """A durable proc could not be found or controlled."""


def stop_named_proc(
    proc: Proc, *, requested_by: str | None = None, must_record: bool = False
) -> Proc:
    """Record stop intent, signal the supervisor, and wait for settlement.

    If the request cannot be saved the stop still goes ahead, and the returned
    row has no ``stop_requested_at``. With *must_record*, nothing is signalled
    then and :class:`ProcControlError` is raised.
    """
    current = _current_stop_owner(proc)
    if current.status in TERMINAL_PROC_STATUSES:
        return current
    if current.status == "settling" or observed_command_has_exited(current):
        return _wait_or_resume_settlement(current)
    unsaved = save_stop_request(proc, requested_by=requested_by, reason="stop")
    current = _current_stop_owner(proc)
    if current.status in TERMINAL_PROC_STATUSES:
        return current
    if current.status == "settling" or observed_command_has_exited(current):
        return _wait_or_resume_settlement(current)
    if unsaved is not None:
        if must_record:
            raise ProcControlError(
                f"the stop of proc {proc.proc_id} could not be recorded, so nothing "
                f"was signalled: {one_line(unsaved)}"
            ) from unsaved
        log.warning(
            "Stopping proc %s without a saved request: %s", proc.proc_id, unsaved
        )
    if supervisor_from_previous_boot(current.supervisor_id):
        return reconcile_named_proc(current)
    if not supervisor_is_alive(current.pid, current.supervisor_id):
        return reconcile_named_proc(current)
    assert current.pid is not None
    try:
        os.kill(current.pid, signal.SIGTERM)
    except ProcessLookupError:
        return reconcile_named_proc(current)
    except PermissionError as exc:
        raise ProcControlError(
            f"permission denied killing proc {current.proc_id}"
        ) from exc
    if unsaved is None:
        finished = wait_for_terminal(current.proc_id, timeout=_STOP_WAIT_SECONDS)
    else:
        # The supervisor finds no request and leaves its row active.
        finished = _wait_for_supervisor_exit(current, timeout=_STOP_WAIT_SECONDS)
    if finished is not None:
        return finished

    def still_executing() -> bool:
        latest = get_proc(current.proc_id)
        return bool(
            latest
            and latest.status == "running"
            and (latest.pid, latest.supervisor_id)
            == (current.pid, current.supervisor_id)
            and not observed_command_has_exited(latest)
            and supervisor_is_alive(latest.pid, latest.supervisor_id)
        )

    terminate_supervisor(
        DetachedSupervisor(pid=current.pid, identity=current.supervisor_id),
        can_signal=still_executing,
    )
    if unsaved is not None:
        # Only this process knows that a person asked for the stop.
        return reconcile_named_proc(current, stop_was_asked_for=True)
    finished = wait_for_terminal(current.proc_id, timeout=2.0)
    return finished or _wait_or_resume_settlement(get_proc(current.proc_id) or current)


def _current_stop_owner(proc: Proc) -> Proc:
    current = get_proc(proc.proc_id)
    if (
        current is None
        or current.created_at != proc.created_at
        or current.request_fingerprint != proc.request_fingerprint
        or (proc.pid is not None and proc.pid != current.pid)
        or (proc.supervisor_id and proc.supervisor_id != current.supervisor_id)
    ):
        raise ProcControlError(f"proc {proc.proc_id} changed before stop")
    return current


def _wait_for_supervisor_exit(proc: Proc, *, timeout: float) -> Proc | None:
    """Wait until *proc*'s supervisor is gone; return its row if that is terminal."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and supervisor_is_alive(
        proc.pid, proc.supervisor_id
    ):
        time.sleep(POLL_SECONDS)
    latest = get_proc(proc.proc_id)
    terminal = latest is not None and latest.status in TERMINAL_PROC_STATUSES
    return latest if terminal else None


def _wait_or_resume_settlement(current: Proc) -> Proc:
    """A late stop must leave a live writer and its frozen result alone."""
    if supervisor_is_alive(current.pid, current.supervisor_id):
        finished = wait_for_terminal(current.proc_id, timeout=_STOP_WAIT_SECONDS)
        if finished is not None:
            return finished
        current = get_proc(current.proc_id) or current
        if supervisor_is_alive(current.pid, current.supervisor_id):
            return current
    return reconcile_named_proc(current)
