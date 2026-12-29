"""Reconciliation of named procs whose supervisor is gone."""

from __future__ import annotations

import os
import signal
import time
from collections.abc import Callable
from datetime import UTC, datetime

from sase.core.cut_off import CUT_OFF_GRACE_SECONDS
from sase.core.process_identity import current_boot_time_utc

from ._submission_shared import POLL_SECONDS
from .identity import (
    supervisor_from_previous_boot,
    supervisor_identity_token,
    supervisor_is_alive,
)
from .models import ACTIVE_PROC_STATUSES, TERMINAL_PROC_STATUSES, Proc
from .runtime import cut_off_age_seconds
from .service_meta import SERVICE_HOST_ORIGIN
from .settlement import (
    is_named_proc_row,
    observed_command_has_exited,
    settle_named_proc,
)
from .store import get_proc, read_procs

_UNCLAIMED_GRACE_SECONDS = 60.0

SUPERVISOR_LOSS_MESSAGE = "supervisor exited without reporting"
REBOOT_LOSS_MESSAGE = (
    "proc supervisor belongs to a previous boot; command outcome is unknown"
)


def reconcile_named_procs(
    *,
    match: Callable[[Proc], bool] | None = None,
) -> list[Proc]:
    """Resume or finish named-proc rows whose supervisor is gone.

    When *match* is given, only rows it accepts are reconciled; the rest
    are left untouched.
    """
    reconciled: list[Proc] = []
    for proc in read_procs(status=ACTIVE_PROC_STATUSES):
        if not is_named_proc_row(proc) or not named_proc_needs_reconciliation(proc):
            continue
        if match is not None and not match(proc):
            continue
        current = get_proc(proc.proc_id)
        if current is None or current.status not in ACTIVE_PROC_STATUSES:
            continue
        finished = reconcile_named_proc(current)
        if finished.status in TERMINAL_PROC_STATUSES:
            reconciled.append(finished)
    return reconciled


def reconcile_named_proc(proc: Proc, *, stop_was_asked_for: bool = False) -> Proc:
    """Settle one active named-proc after loss, reboot, or a crash boundary.

    *stop_was_asked_for* stands in for a stop request that could not be saved.
    """
    current = get_proc(proc.proc_id) or proc
    if current.status in TERMINAL_PROC_STATUSES:
        return current
    reboot = supervisor_from_previous_boot(current.supervisor_id)
    if (
        not reboot
        and current.pgid is not None
        # The group may have a new owner. The service host checks that when it
        # starts, and stops what an earlier host left behind.
        and current.origin != SERVICE_HOST_ORIGIN
        and not observed_command_has_exited(current)
    ):
        _signal_leftover_group(current.pgid)
    if reboot:
        reason = "reboot"
        message = REBOOT_LOSS_MESSAGE
    elif (
        (current.stop_requested_at or stop_was_asked_for)
        and current.status != "settling"
        and not observed_command_has_exited(current)
    ):
        reason = "stop"
        message = "proc killed"
    elif current.status == "pending" and current.supervisor_id is None:
        if _reserved_before_boot(current):
            # The restart ended this start, so it is not a launch failure that
            # owners may act on as if it had just happened.
            reason = "reboot"
            message = REBOOT_LOSS_MESSAGE
        else:
            reason = "launch-failure"
            message = SUPERVISOR_LOSS_MESSAGE
    else:
        reason = "supervisor-loss"
        message = SUPERVISOR_LOSS_MESSAGE
        # Deferred to keep supervisor storage out of the TUI import closure
        # (import budget).
        from .supervisor_storage import last_supervisor_error

        if diagnostic := last_supervisor_error(current.proc_id):
            message += f"; last supervisor error: {diagnostic}"
    status = "killed" if reason == "stop" else "error"
    owner = (
        current.supervisor_id or f"reconcile-{supervisor_identity_token(os.getpid())}"
    )
    return settle_named_proc(
        current.proc_id,
        supervisor_id=owner,
        status=status,
        message=message,
        termination_reason=reason,
        exit_code=current.exit_code,
    )


def named_proc_needs_reconciliation(proc: Proc) -> bool:
    """Return whether an active named-proc row lost its supervisor for good."""
    # legacy sase-shell spelling: pre-rename rows carry ``proc-shell``.
    if proc.lifecycle not in ("named-proc", "proc-shell"):
        return False
    if proc.status == "settling":
        return not supervisor_is_alive(proc.pid, proc.supervisor_id)
    if supervisor_from_previous_boot(proc.supervisor_id):
        return True
    if proc.pid is not None:
        return not supervisor_is_alive(
            proc.pid, proc.supervisor_id
        ) and not _was_just_cut_off(proc.proc_id)
    return _age_seconds(proc.created_at) >= _UNCLAIMED_GRACE_SECONDS


def _was_just_cut_off(proc_id: str) -> bool:
    """Return whether the supervisor was told to exit a moment ago, unasked.

    The machine may be going down, and reconciliation can still run then. It
    would call the command lost for another reason than the restart, so it
    gives the machine time to go.
    """
    age = cut_off_age_seconds(proc_id)
    return age is not None and 0 <= age < CUT_OFF_GRACE_SECONDS


def _signal_leftover_group(pgid: int) -> None:
    if pgid <= 0 or pgid == os.getpgrp():
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return
        except PermissionError:
            break
        time.sleep(POLL_SECONDS)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _age_seconds(timestamp: str) -> float:
    created = _parse_utc(timestamp)
    return 0.0 if created is None else (datetime.now(UTC) - created).total_seconds()


def _reserved_before_boot(proc: Proc) -> bool:
    """Return whether *proc*'s row was created before the machine last started."""
    created = _parse_utc(proc.created_at)
    boot_time = current_boot_time_utc()
    return created is not None and boot_time is not None and created < boot_time


def _parse_utc(timestamp: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed
