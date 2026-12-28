"""Stop the daemon procs that a dead service host left running.

Service procs run in sessions of their own, so they survive a host that is
killed before it can stop them. The next host would then start a second copy
beside each one: a gateway that cannot bind its port, or a second receiver
that takes messages from the first.

A pid alone does not prove that a process is the one a row describes. A signal
goes out only while the row, the session, the start time and the environment
all agree. Whatever cannot be proven is left running, and reported.
"""

from __future__ import annotations

import os
import re
import signal
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from sase.ace.hooks.processes import is_process_running
from sase.core.process_identity import (
    current_boot_time_utc,
    process_environment_has,
    process_identity_token,
    process_started_at_unix,
)
from sase.procs import ACTIVE_PROC_STATUSES, Proc, get_proc, read_procs
from sase.procs.service_meta import SERVICE_HOST_ORIGIN, SERVICE_PROC_MODE_DAEMON
from sase.procs.settlement import settle_named_proc
from sase.service.paths import service_proc_dir

_STOP_TIMEOUT_SECONDS = 10.0
_KILL_TIMEOUT_SECONDS = 5.0
_POLL_SECONDS = 0.1
# Row timestamps have whole seconds, and a start time on Linux is derived from
# the uptime, which adds a few hundredths.
_START_SLACK_SECONDS = 1.5

_HOST_RESERVATION = re.compile(r"service-host:(\d+)")

_Match = Literal["same", "different", "unknown"]


@dataclass(frozen=True)
class _Orphan:
    """A row of a dead host whose process was proven to be the recorded one."""

    row: Proc
    name: str
    host_pid: int
    pid: int
    identity: str


def stop_orphaned_service_procs() -> None:
    """Stop and settle every daemon proc of earlier hosts; never raises.

    The caller must hold this home's host lock, which proves that every other
    host named by a row is dead.
    """
    try:
        rows = read_procs(status=ACTIVE_PROC_STATUSES)
    except Exception as exc:  # noqa: BLE001 - long-lived host must keep running.
        _say(f"could not look for leftover service procs: {exc}")
        return
    orphans: list[_Orphan] = []
    for row in rows:
        try:
            orphan = _examine(row)
        except Exception as exc:  # noqa: BLE001 - one bad row must not hide the next.
            _say(f"could not check leftover service proc {row.proc_id}: {exc}")
            continue
        if orphan is not None:
            orphans.append(orphan)
    _stop(orphans)


def _examine(row: Proc) -> _Orphan | None:
    """Settle or report *row*, or return it when its process must be stopped."""
    host_pid = _earlier_host_pid(row)
    if host_pid is None or row.service is None:
        return None
    name = row.service.name or row.label
    pid = row.pid
    created = _parse_time(row.created_at)
    boot = current_boot_time_utc()
    if created is not None and boot is not None and created < boot:
        _settle_lost(
            row, name, f"lost: service host {host_pid} ran before a reboot", "reboot"
        )
        return None
    if pid is None or pid <= 1:
        _leave(name, pid, "its row names no process")
        return None
    if not is_process_running(pid):
        _settle_lost(row, name, f"lost: left behind by service host {host_pid}")
        return None
    identity = process_identity_token(pid)
    match = _match_process(row, name, pid, identity)
    if match == "different":
        _settle_lost(
            row,
            name,
            f"lost: left behind by service host {host_pid}; "
            f"pid {pid} is another process now",
        )
        return None
    if match == "unknown":
        _leave(name, pid, "it cannot be proven to be this proc")
        return None
    if (
        row.status != "running"
        or row.supervisor_id != f"{row.reserved_by}:{row.proc_id}"
    ):
        _leave(name, pid, f"its row does not allow a stop (status {row.status})")
        return None
    return _Orphan(row=row, name=name, host_pid=host_pid, pid=pid, identity=identity)


def _earlier_host_pid(row: Proc) -> int | None:
    """Return the pid of the other host that owns daemon *row*, if any."""
    if (
        row.origin != SERVICE_HOST_ORIGIN
        or row.service is None
        or row.service.mode != SERVICE_PROC_MODE_DAEMON
    ):
        return None
    reservation = _HOST_RESERVATION.fullmatch(row.reserved_by or "")
    if reservation is None:
        return None
    host_pid = int(reservation.group(1))
    return None if host_pid == os.getpid() else host_pid


def _match_process(row: Proc, name: str, pid: int, identity: str) -> _Match:
    """Compare the live process at *pid* with the one *row* recorded."""
    if pid == os.getpid():
        return "different"
    if row.pgid != pid or pid == os.getpgrp():
        return "unknown"
    leads = _leads_its_session(pid)
    if leads is None:
        return "unknown"
    if not leads:
        # The host started it as a session leader, which it cannot stop being.
        return "different"
    created = _parse_time(row.created_at)
    claimed = _parse_time(row.supervisor_claimed_at)
    started = process_started_at_unix(identity) if identity else None
    if (
        created is None
        or claimed is None
        or started is None
        or current_boot_time_utc() is None
    ):
        return "unknown"
    in_time = (
        created.timestamp() - _START_SLACK_SECONDS
        <= started
        <= claimed.timestamp() + _START_SLACK_SECONDS
    )
    marked = _has_markers(name, pid)
    if in_time and marked is not False:
        return "same" if marked else "unknown"
    # With our markers but a wrong start time, the clock may have been changed.
    return "unknown" if marked else "different"


def _leads_its_session(pid: int) -> bool | None:
    try:
        return os.getsid(pid) == pid and os.getpgid(pid) == pid
    except OSError:
        return None


def _has_markers(name: str, pid: int) -> bool | None:
    """Return whether *pid* has the environment a host gives proc *name*."""
    return process_environment_has(
        pid,
        {
            "SASE_SERVICE_PROC": name,
            "SASE_SERVICE_PROC_DIR": str(service_proc_dir(name)),
        },
    )


def _stop(orphans: list[_Orphan]) -> None:
    """Stop verified *orphans* together and settle the ones that are gone."""
    signalled: list[_Orphan] = []
    for orphan in orphans:
        try:
            if _signal_group(orphan, signal.SIGTERM):
                signalled.append(orphan)
            elif _leader_is_gone(orphan):
                _settle_lost(
                    orphan.row,
                    orphan.name,
                    f"lost: left behind by service host {orphan.host_pid}",
                )
            else:
                _leave(orphan.name, orphan.pid, "it changed before the stop")
        except Exception as exc:  # noqa: BLE001 - one bad row must not hide the next.
            _leave(orphan.name, orphan.pid, f"the stop failed: {exc}")
    left = _wait_until_gone(signalled, _STOP_TIMEOUT_SECONDS)
    for orphan in left:
        try:
            _signal_group(orphan, signal.SIGKILL)
        except Exception as exc:  # noqa: BLE001 - one bad row must not hide the next.
            _say(f"could not kill {orphan.name} (pid {orphan.pid}): {exc}")
    left = _wait_until_gone(left, _KILL_TIMEOUT_SECONDS)
    for orphan in signalled:
        if orphan in left:
            _leave(orphan.name, orphan.pid, "it did not stop")
            continue
        try:
            _settle(
                orphan.row,
                orphan.name,
                status="killed",
                message=f"stopped: left running by service host {orphan.host_pid}",
                reason="stop",
            )
        except Exception as exc:  # noqa: BLE001 - one bad row must not hide the next.
            _say(f"stopped {orphan.name} but could not settle its row: {exc}")


def _signal_group(orphan: _Orphan, sig: int) -> bool:
    """Signal *orphan*'s group if everything still matches at this moment."""
    if (
        get_proc(orphan.row.proc_id) != orphan.row
        or not orphan.identity
        or process_identity_token(orphan.pid) != orphan.identity
        or not _leads_its_session(orphan.pid)
        or not _has_markers(orphan.name, orphan.pid)
    ):
        return False
    try:
        os.killpg(orphan.pid, sig)
    except ProcessLookupError:
        return False
    return True


def _wait_until_gone(orphans: list[_Orphan], timeout: float) -> list[_Orphan]:
    """Wait for *orphans* together; return those still there after *timeout*."""
    deadline = time.monotonic() + timeout
    left = list(orphans)
    while True:
        left = [orphan for orphan in left if not _group_is_gone(orphan)]
        if not left or time.monotonic() >= deadline:
            return left
        time.sleep(_POLL_SECONDS)


def _leader_is_gone(orphan: _Orphan) -> bool:
    if not is_process_running(orphan.pid):
        return True
    identity = process_identity_token(orphan.pid)
    return bool(identity) and identity != orphan.identity


def _group_is_gone(orphan: _Orphan) -> bool:
    """Return whether the leader and what it started in its group are gone.

    The group can hold a port after its leader exits. Its number cannot be
    reused while it has members, so asking about it is safe.
    """
    if not _leader_is_gone(orphan):
        return False
    try:
        os.killpg(orphan.pid, 0)
    except OSError:
        # macOS answers EPERM for a group with nothing but zombies.
        return True
    return False


def _settle_lost(
    row: Proc, name: str, message: str, reason: str = "supervisor-loss"
) -> None:
    _settle(row, name, status="error", message=message, reason=reason)


def _settle(row: Proc, name: str, *, status: str, message: str, reason: str) -> None:
    # A result that was frozen earlier wins over the one given here.
    settled = settle_named_proc(
        row.proc_id,
        supervisor_id=row.supervisor_id or f"{row.reserved_by}:{row.proc_id}",
        status=status,
        message=message,
        termination_reason=reason,
        exit_code=row.exit_code,
    )
    _say(f"leftover {name} (pid {row.pid}): {settled.message}")


def _leave(name: str, pid: int | None, why: str) -> None:
    _say(f"leftover {name} (pid {pid}) is left alone: {why}")


def _say(message: str) -> None:
    print(f"sase service host: {message}", file=sys.stderr)


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


__all__ = ["stop_orphaned_service_procs"]
