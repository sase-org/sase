"""Service-proc restart helpers for ``sase update``."""

from __future__ import annotations

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from sase.axe.process import is_axe_running
from sase.main.update_types import (
    RestartInfo,
    RestartSchedulerFn,
    RestartServiceProcFn,
    SchedulerRunningFn,
)
from sase.service.actions import (
    ServiceProcActionError,
    ServiceProcActionOutcome,
    restart_service_proc,
    wait_for_service_proc_request,
)
from sase.service.config import ServiceConfigError
from sase.service.control import current_service_status
from sase.service.status import ServiceStatusProc

SCHEDULER_PROC = "scheduler"
GATEWAY_PROC = "gateway"

#: How long ``sase update`` waits for the host to confirm one proc restart.
_RESTART_CONFIRM_TIMEOUT_SECONDS = 25.0


def preload_restart_path() -> None:
    """Load what the restarts need while the old code is still on disk.

    ``sase update`` replaces its own code mid-run. Reading service status
    imports many modules lazily, including the Rust extension and the plugins
    the configuration names, so no fixed import list covers it. One status read
    before the swap does; requesting and confirming a restart then import
    nothing new.
    """
    try:
        current_service_status()
    except Exception:  # noqa: BLE001 - the restart itself reports a bad status.
        return


def restart_skipped(*, changed: bool, proc: str = SCHEDULER_PROC) -> RestartInfo:
    if changed:
        return RestartInfo(
            attempted=False,
            status="skipped_not_running",
            reason=f"{proc} is not running",
        )
    return RestartInfo(
        attempted=False,
        status="skipped_no_change",
        reason="no code changed",
    )


def restart_skipped_core_bindings(proc: str = SCHEDULER_PROC) -> RestartInfo:
    """Skip restart when the installed Rust extension failed binding checks."""
    reason = (
        "sase-core-rs is missing bindings required by this sase version; clean or "
        "update the sase-core checkout to the pinned revision, then rerun `sase update`"
    )
    return RestartInfo(
        attempted=False,
        status="skipped_core_bindings",
        message=f"{proc.capitalize()} restart skipped because {reason}.",
        reason=reason,
    )


def restart_scheduler_service_proc(
    *,
    reason: str | None = None,
) -> ServiceProcActionOutcome:
    """Ask the service host to restart the ``scheduler`` service proc."""
    return restart_service_proc(SCHEDULER_PROC, actor="cli", reason=reason)


def restart_after_update(
    *,
    changed: bool,
    scheduler_running_fn: SchedulerRunningFn = is_axe_running,
    restart_scheduler_fn: RestartSchedulerFn = restart_scheduler_service_proc,
    source: str = "sase update",
    timeout: float = _RESTART_CONFIRM_TIMEOUT_SECONDS,
) -> RestartInfo:
    if not changed:
        return restart_skipped(changed=False)
    try:
        scheduler_running = scheduler_running_fn()
    except Exception as exc:  # noqa: BLE001 - update succeeded; report restart only.
        return RestartInfo(
            attempted=False,
            status="failed",
            message=f"could not check scheduler status: {exc}",
        )
    if not scheduler_running:
        return restart_skipped(changed=True)

    return _request_restart(
        restart_scheduler_fn,
        old_pid=_current_scheduler_pid(),
        source=source,
        timeout=timeout,
    )


def restart_gateway_after_update(
    *,
    changed: bool,
    core_bindings_failed: bool = False,
    source: str = "sase update",
    timeout: float = _RESTART_CONFIRM_TIMEOUT_SECONDS,
) -> RestartInfo:
    """Restart a running ``gateway`` service proc so it serves the new code.

    This does not depend on the scheduler, and it never raises: the update has
    already succeeded, so every problem becomes a reported status.
    """
    if core_bindings_failed:
        return restart_skipped_core_bindings(GATEWAY_PROC)
    if not changed:
        return restart_skipped(changed=False, proc=GATEWAY_PROC)
    try:
        row = _service_proc_row(GATEWAY_PROC)
    except Exception as exc:  # noqa: BLE001 - update succeeded; report restart only.
        return RestartInfo(
            attempted=False,
            status="failed",
            message=f"could not check gateway status: {exc}",
        )
    # A stopped or disabled gateway can still be alive while the host winds it
    # down, and a restart request would clear its stop marker.
    if row is None or row.state != "running" or row.desired != "running":
        return restart_skipped(changed=True, proc=GATEWAY_PROC)
    try:
        return _request_restart(
            _restart_gateway_service_proc,
            old_pid=row.pid,
            source=source,
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001 - update succeeded; report restart only.
        return RestartInfo(
            attempted=True,
            status="failed",
            message=f"could not restart the gateway: {exc}",
        )


def _restart_gateway_service_proc(
    *,
    reason: str | None = None,
) -> ServiceProcActionOutcome:
    """Ask the service host to restart the ``gateway`` service proc."""
    return restart_service_proc(GATEWAY_PROC, actor="cli", reason=reason)


def _service_proc_row(name: str) -> ServiceStatusProc | None:
    """Return the current status row of one configured service proc."""
    snapshot = current_service_status()
    return next((proc for proc in snapshot.procs if proc.name == name), None)


def _current_scheduler_pid() -> int | None:
    try:
        row = _service_proc_row(SCHEDULER_PROC)
    except Exception:  # noqa: BLE001 - update succeeded; report restart only.
        return None
    return row.pid if row is not None else None


def _request_restart(
    restart_fn: RestartServiceProcFn,
    *,
    old_pid: int | None,
    source: str,
    timeout: float,
) -> RestartInfo:
    """Request one service proc restart and wait for the host to confirm it."""
    try:
        outcome = restart_fn(reason=source)
    except (ServiceProcActionError, ServiceConfigError) as exc:
        return RestartInfo(
            attempted=True,
            status="failed",
            message=str(exc),
        )
    return _confirm_restart(outcome, old_pid=old_pid, timeout=timeout)


def _confirm_restart(
    outcome: ServiceProcActionOutcome,
    *,
    old_pid: int | None,
    timeout: float,
) -> RestartInfo:
    if outcome.generation is None or not outcome.nudged:
        return RestartInfo(
            attempted=True,
            status="unconfirmed",
            message=outcome.message,
        )
    completed = wait_for_service_proc_request(
        outcome.name, outcome.generation, timeout=timeout
    )
    if completed is None:
        return RestartInfo(
            attempted=True,
            status="unconfirmed",
            message=(
                f"{outcome.message} (generation {outcome.generation}); the service "
                f"host did not confirm within {timeout:g}s"
            ),
        )
    if completed.outcome not in ("restarted", "started", "already_running"):
        return RestartInfo(
            attempted=True,
            status="failed",
            message=completed.error
            or f"{outcome.name} restart reported {completed.outcome!r}",
        )
    if old_pid is not None and completed.pid is not None:
        message = (
            f"service proc {outcome.name} restarted: "
            f"pid {old_pid} -> pid {completed.pid}"
        )
    else:
        message = outcome.message
    return RestartInfo(
        attempted=True,
        status="restarted",
        message=message,
    )


def render_restart_info(
    restart: RestartInfo,
    *,
    console: Console,
    quiet: bool,
    purpose: str = "load the updated code",
    proc: str = SCHEDULER_PROC,
) -> None:
    title = f"{proc.capitalize()} Restart"
    if restart.status in ("skipped_no_change", "skipped_not_running"):
        return
    text = Text()
    if restart.status == "restarted":
        text.append("↻ ", style="green")
        text.append(restart.message, style="green")
        text.append(f" to {purpose}.", style="dim")
    else:
        text.append("⚠ ", style="yellow")
        text.append(
            restart.message or f"{proc.capitalize()} restart failed.", style="yellow"
        )
    console.print(text if quiet else Panel(text, title=title, border_style="cyan"))
