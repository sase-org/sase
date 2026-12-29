"""Submission and control APIs for durable procs."""

from __future__ import annotations

import logging
import os
import signal
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from sase.ace.hooks.processes import is_process_running

from .models import (
    ACTIVE_PROC_STATUSES,
    COMMAND_PROC_KIND,
    DETACHED_PROC_KIND,
    TERMINAL_PROC_STATUSES,
    TUI_PROC_KIND,
    Proc,
)
from .identity import supervisor_is_alive
from .request import ProcSubmitRequest
from .submission import (
    ProcControlError,
    ProcSubmitError,
    named_proc_needs_reconciliation,
    reconcile_named_procs,
    stop_named_proc,
    submit_proc_request,
)
from .settlement import is_named_proc_row
from .store import get_proc, read_procs, update_proc

log = logging.getLogger(__name__)

LineCallback = Callable[[str], None]

_INITIAL_POLL_SECONDS = 0.05
_MAX_POLL_SECONDS = 0.5
_WAIT_RECONCILE_INTERVAL_SECONDS = 0.25

# How long a supervisor-owned legacy row may sit without a supervisor pid
# before reconciliation treats it as a submit that died before it spawned.
_UNCLAIMED_GRACE_SECONDS = 60.0

# Kinds whose legacy rows are driven by ``sase.procs.legacy_supervisor``.
_SUPERVISOR_OWNED_KINDS = frozenset({COMMAND_PROC_KIND, DETACHED_PROC_KIND})


def submit_proc(
    argv: Sequence[str],
    *,
    label: str,
    cwd: str | Path,
    session_id: str | None = None,
    project: str | None = None,
    workspace_num: int | None = None,
    tags: Sequence[str] = (),
    origin: str = "api",
    cl_name: str | None = None,
    env: Mapping[str, str] | None = None,
    proc_name: str | None = None,
    shell_name: str | None = None,
    concurrency_keys: Sequence[str] = (),
    timeout_seconds: int | None = None,
    idle_timeout_seconds: int | None = None,
) -> Proc:
    """Record and detach a command proc under the proc supervisor."""
    # legacy sase-shell spelling
    effective_name = proc_name if proc_name is not None else shell_name
    return submit_proc_request(
        ProcSubmitRequest(
            argv=argv,
            kind=COMMAND_PROC_KIND,
            label=label,
            cwd=cwd,
            session_id=session_id,
            session_label=_session_label(session_id),
            project=project,
            workspace_num=workspace_num,
            tags=tags,
            origin=origin,
            cl_name=cl_name,
            env=env,
            proc_name=effective_name,
            concurrency_keys=concurrency_keys,
            timeout_seconds=timeout_seconds,
            idle_timeout_seconds=idle_timeout_seconds,
        )
    )


def submit_detached_proc(
    argv: Sequence[str],
    *,
    label: str,
    cwd: str | Path,
    origin: str,
    project: str | None = None,
    workspace_num: int | None = None,
    tags: Sequence[str] = (),
    cl_name: str | None = None,
    env: Mapping[str, str] | None = None,
    proc_name: str | None = None,
    shell_name: str | None = None,
    concurrency_keys: Sequence[str] = (),
    timeout_seconds: int | None = None,
    idle_timeout_seconds: int | None = None,
) -> Proc:
    """Legacy wrapper that records an unattributed command proc.

    New proc rows no longer use ``detached`` as an execution kind. This API
    stays import-compatible for older plugins and callers that want no session
    attribution; ``origin`` remains required so the row still records where the
    work came from.
    """
    # legacy sase-shell spelling
    effective_name = proc_name if proc_name is not None else shell_name
    return submit_proc_request(
        ProcSubmitRequest(
            argv=argv,
            kind=COMMAND_PROC_KIND,
            label=label,
            cwd=cwd,
            session_id=None,
            project=project,
            workspace_num=workspace_num,
            tags=tags,
            origin=origin,
            cl_name=cl_name,
            env=env,
            proc_name=effective_name,
            concurrency_keys=concurrency_keys,
            timeout_seconds=timeout_seconds,
            idle_timeout_seconds=idle_timeout_seconds,
        )
    )


def wait_for_proc(
    proc_id: str,
    *,
    timeout: float | None = None,
    on_line: LineCallback | None = None,
) -> Proc:
    """Wait for a proc, streaming newly retained log lines through ``on_line``."""
    started = time.monotonic()
    delay = _INITIAL_POLL_SECONDS
    next_reconcile_at = started
    seen_log = ""
    buffered = ""
    while True:
        proc = get_proc(proc_id)
        if proc is None:
            raise ProcControlError(f"no proc with id {proc_id!r}")

        current_log = _read_retained_log(Path(proc.log_path))
        new_text = _new_log_text(seen_log, current_log)
        seen_log = current_log
        if on_line is not None:
            buffered = _emit_complete_lines(buffered + new_text, on_line)

        if proc.status in TERMINAL_PROC_STATUSES:
            if on_line is not None and buffered:
                on_line(buffered.rstrip("\r"))
            return proc
        now = time.monotonic()
        if now >= next_reconcile_at:
            proc = _reconcile_wait_target(proc)
            if proc.status in TERMINAL_PROC_STATUSES:
                current_log = _read_retained_log(Path(proc.log_path))
                new_text = _new_log_text(seen_log, current_log)
                seen_log = current_log
                if on_line is not None:
                    buffered = _emit_complete_lines(buffered + new_text, on_line)
                if on_line is not None and buffered:
                    on_line(buffered.rstrip("\r"))
                return proc
            next_reconcile_at = now + _WAIT_RECONCILE_INTERVAL_SECONDS
        if timeout is not None and time.monotonic() - started >= timeout:
            raise TimeoutError(f"timed out waiting for proc {proc_id}")
        time.sleep(delay)
        delay = min(delay * 1.5, _MAX_POLL_SECONDS)


def kill_proc(proc_id: str) -> Proc:
    """Stop a proc: intent plus signal for named-procs, legacy terminal write."""
    proc = get_proc(proc_id)
    if proc is None:
        raise ProcControlError(f"no proc with id {proc_id!r}")
    if proc.status in TERMINAL_PROC_STATUSES:
        return proc
    if proc.kind == TUI_PROC_KIND:
        raise ProcControlError(
            "TUI-owned procs can only be killed from their owning sase's TUI session"
        )
    if is_named_proc_row(proc):
        return stop_named_proc(proc)
    return _legacy_kill_proc(proc)


def reconcile_running_procs() -> list[Proc]:
    """Mark active rows whose supervisor died without terminalizing them."""
    reconciled = reconcile_named_procs()
    for proc in read_procs(status=ACTIVE_PROC_STATUSES):
        if is_named_proc_row(proc) or not _legacy_is_orphaned(proc):
            continue
        current = get_proc(proc.proc_id)
        if current is None or current.status not in ACTIVE_PROC_STATUSES:
            continue
        if is_named_proc_row(current):
            continue
        outcome = update_proc(
            proc.proc_id,
            status="error",
            message="supervisor exited without reporting",
            finished_at=_utc_timestamp(),
        )
        if outcome.proc is not None:
            reconciled.append(outcome.proc)
    return reconciled


def proc_needs_reconciliation(proc: Proc) -> bool:
    """Return whether :func:`reconcile_running_procs` would settle an active row."""
    if is_named_proc_row(proc):
        return named_proc_needs_reconciliation(proc)
    return _legacy_is_orphaned(proc)


def _reconcile_wait_target(proc: Proc) -> Proc:
    if not is_named_proc_row(proc):
        return proc
    for reconciled in reconcile_named_procs():
        if reconciled.proc_id == proc.proc_id:
            return reconciled
    return get_proc(proc.proc_id) or proc


def _legacy_kill_proc(proc: Proc) -> Proc:
    if proc.pid is not None and not _supervisor_process_matches(proc):
        update_proc(
            proc.proc_id,
            status="error",
            message="supervisor exited without reporting",
            finished_at=_utc_timestamp(),
        )
        raise ProcControlError(
            f"proc {proc.proc_id} no longer belongs to its recorded supervisor"
        )

    errors: list[OSError] = []
    if proc.pid is not None:
        try:
            update_proc(
                proc.proc_id,
                stop_requested_by=f"pid-{os.getpid()}",
                stop_requested_at=_utc_timestamp(),
                stop_reason="stop",
            )
        except Exception as exc:  # noqa: BLE001 - the stop goes ahead regardless.
            log.warning(
                "Stopping proc %s without a saved request: %s", proc.proc_id, exc
            )
        _signal_target(os.kill, proc.pid, errors)
    if errors:
        error = errors[0]
        if isinstance(error, PermissionError):
            raise ProcControlError(
                f"permission denied killing proc {proc.proc_id}"
            ) from error
        raise ProcControlError(
            f"could not kill proc {proc.proc_id}: {error}"
        ) from error

    outcome = update_proc(
        proc.proc_id,
        status="killed",
        message="proc killed",
        finished_at=_utc_timestamp(),
    )
    if outcome.proc is None:
        raise ProcControlError(
            f"proc {proc.proc_id!r} disappeared before it was killed"
        )
    return outcome.proc


def _legacy_is_orphaned(proc: Proc) -> bool:
    if proc.pid is not None:
        if proc.kind in _SUPERVISOR_OWNED_KINDS:
            return not _supervisor_process_matches(proc)
        return not is_process_running(proc.pid)
    if proc.kind not in _SUPERVISOR_OWNED_KINDS:
        return False
    return _age_seconds(proc.created_at) >= _UNCLAIMED_GRACE_SECONDS


def _supervisor_process_matches(proc: Proc) -> bool:
    """Compatibility alias used by CLI tests that stub supervisor liveness."""
    return _legacy_supervisor_process_matches(proc)


def _legacy_supervisor_process_matches(proc: Proc) -> bool:
    pid = proc.pid
    if pid is None or not is_process_running(pid):
        return False
    if proc.supervisor_id:
        return supervisor_is_alive(pid, proc.supervisor_id)
    try:
        argv = [
            value.decode("utf-8", errors="replace")
            for value in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            if value
        ]
    except OSError:
        return False
    try:
        module_index = argv.index("-m")
        proc_id_index = argv.index("--proc-id")
    except ValueError:
        return False
    module = argv[module_index + 1] if module_index + 1 < len(argv) else ""
    return (
        module in {"sase.procs.supervisor", "sase.procs.legacy_supervisor"}
        and proc_id_index + 1 < len(argv)
        and argv[proc_id_index + 1] == proc.proc_id
    )


def _age_seconds(timestamp: str) -> float:
    try:
        created = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return (datetime.now(UTC) - created).total_seconds()


def _utc_timestamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _session_label(session_id: str | None) -> str | None:
    if session_id is None:
        return None
    try:
        from sase.sessions import live_sessions, session_display_label

        identity = next(
            (item for item in live_sessions() if item.session_id == session_id),
            None,
        )
        return session_display_label(identity) if identity is not None else None
    except Exception:
        return None


def _read_retained_log(path: Path) -> str:
    chunks: list[str] = []
    for candidate in (path.with_name(f"{path.name}.1"), path):
        try:
            chunks.append(candidate.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass
    return "".join(chunks)


def _new_log_text(previous: str, current: str) -> str:
    if current.startswith(previous):
        return current[len(previous) :]
    if previous.endswith(current):
        return ""
    anchor = previous[-4096:]
    if anchor:
        offset = current.find(anchor)
        if offset >= 0:
            return current[offset + len(anchor) :]
    return current


def _emit_complete_lines(text: str, on_line: LineCallback) -> str:
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith(("\n", "\r")):
        pending = lines.pop()
    else:
        pending = ""
    for line in lines:
        on_line(line.rstrip("\r\n"))
    return pending


def _signal_target(
    send: Callable[[int, int], None],
    target: int,
    errors: list[OSError],
) -> None:
    try:
        send(target, signal.SIGTERM)
    except ProcessLookupError:
        pass
    except OSError as exc:
        errors.append(exc)


__all__ = [
    "ProcControlError",
    "ProcSubmitError",
    "kill_proc",
    "reconcile_running_procs",
    "submit_detached_proc",
    "submit_proc",
    "submit_proc_request",
    "wait_for_proc",
]
