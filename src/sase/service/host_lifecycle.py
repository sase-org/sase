"""Foreground lifecycle orchestration for the service host."""

from __future__ import annotations

import os
import signal
import sys
import time
from typing import Any

from sase.config.core import set_include_local_config
from sase.procs.oneshot import settle_orphaned_oneshots
from sase.service.control import ServiceHostLock
from sase.service.env import load_service_environment
from sase.service.host_orphans import stop_orphaned_service_procs
from sase.service.host_registry import (
    SERVICE_ALLOW_SECOND_HOST_ENV,
    ServiceHostRegistrationResult,
    current_host_unit,
    register_service_host,
)
from sase.service.host_reporting import write_current_host_status
from sase.service.state import clear_service_host

_STARTUP_LOCK_RETRY_SECONDS = 1.0
_STARTUP_LOCK_POLL_SECONDS = 0.02
_RESTART_LOOK_SECONDS = 10.0


def run_host(host: Any, reconcile_seconds: float) -> int:
    """Run a host until it receives a shutdown signal."""
    set_include_local_config(False)
    load_service_environment(override_existing=True)
    lock = _acquire_startup_lock()
    if lock is None:
        print("sase service run: service host is already running", file=sys.stderr)
        return 1
    registration = None
    try:
        registered = _register_account_host()
        if registered.refused:
            print(registered.message, file=sys.stderr)
            return 1
        registration = registered.registration
        lock.write_holder_pid()
        _install_signal_handlers(host)
        _settle_orphaned_oneshots_at_startup()
        _look_after_boot_at_startup()
        host._record_heartbeat()
        # After the heartbeat, which a detached start waits for, and before any
        # launch, which a leftover proc could get in the way of.
        stop_orphaned_service_procs()
        if host._running:
            host._reconcile_once()
        while host._running:
            host._nudge.wait(reconcile_seconds)
            host._nudge.clear()
            host._reconcile_once()
        host._stop_all_children()
        write_current_host_status(host, host_exited=True)
        clear_service_host(os.getpid())
        return 0
    except KeyboardInterrupt:
        host._stop_all_children()
        clear_service_host(os.getpid())
        return 130
    finally:
        if registration is not None:
            registration.release()
        lock.release()


def _register_account_host() -> ServiceHostRegistrationResult:
    """Register in the account-wide host registry, or refuse a second host.

    The per-home ``host.lock`` already refuses a second host for the same
    SASE home; the registry also sees hosts running against other homes.
    An unusable registry directory never stops the host from starting.
    """
    try:
        result = register_service_host(
            unit=current_host_unit(),
            agent_name=_env_text("SASE_AGENT_NAME"),
            allow_second_reason=_env_text(SERVICE_ALLOW_SECOND_HOST_ENV),
        )
    except OSError as exc:
        print(
            f"sase service host: account host registry unavailable ({exc}); "
            "starting unregistered",
            file=sys.stderr,
        )
        return ServiceHostRegistrationResult(registration=None)
    if result.message and not result.refused:
        print(result.message, file=sys.stderr)
    return result


def _env_text(name: str) -> str | None:
    return (os.environ.get(name) or "").strip() or None


def _settle_orphaned_oneshots_at_startup() -> None:
    """Settle orphaned oneshot rows without letting a store error stop the host."""
    try:
        settle_orphaned_oneshots()
    except Exception as exc:  # noqa: BLE001 - long-lived host must keep running.
        print(f"sase service host oneshot settle error: {exc}", file=sys.stderr)


def _look_after_boot_at_startup() -> None:
    """Find the agents that a restart of the machine cut off, for a short time.

    This comes before any child starts, so that no cleanup job takes the place of
    an agent that comes back. The ``reboot_recovery`` job goes on from here.
    """
    try:
        from sase.core.process_identity import current_boot_id
        from sase.reboot.recovery import look_after_boot
        from sase.reboot.store import RebootStore

        if not current_boot_id():
            return
        problem = look_after_boot(RebootStore(), seconds=_RESTART_LOOK_SECONDS)
    except Exception as exc:  # noqa: BLE001 - long-lived host must keep running.
        problem = str(exc) or type(exc).__name__
    if problem is not None:
        print(
            f"sase service host: the look for agents that a restart cut off is "
            f"left to the reboot_recovery job: {problem}",
            file=sys.stderr,
        )


def _acquire_startup_lock() -> ServiceHostLock | None:
    """Take the host lifetime lock, tolerating momentary contention.

    A single nonblocking attempt cannot tell a live host from a status
    probe (or racing starter) that happens to hold the lock file at that
    instant, and the loser would falsely exit as "already running". A live
    host holds the lock for its whole lifetime, so retrying briefly keeps
    genuine convergence while riding out transient holders.
    """
    deadline = time.monotonic() + _STARTUP_LOCK_RETRY_SECONDS
    while True:
        lock = ServiceHostLock.acquire(blocking=False)
        if lock is not None:
            return lock
        if time.monotonic() >= deadline:
            return None
        time.sleep(_STARTUP_LOCK_POLL_SECONDS)


def _install_signal_handlers(host: Any) -> None:
    def shutdown(_signum: int, _frame: object) -> None:
        host._running = False
        host._nudge.set()

    def nudge(_signum: int, _frame: object) -> None:
        host._nudge.set()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    if hasattr(signal, "SIGUSR1"):
        signal.signal(signal.SIGUSR1, nudge)
