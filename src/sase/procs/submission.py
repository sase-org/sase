"""Typed named-proc submission over the Rust lifecycle and detached supervisor."""

from __future__ import annotations

import logging
import os
import signal
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import NoReturn

from sase.core.cut_off import CUT_OFF_GRACE_SECONDS
from sase.core.process_identity import current_boot_time_utc
from sase.env_contracts import SASE_GATE_RUN_ID_ENV

from .identity import (
    supervisor_from_previous_boot,
    supervisor_identity_token,
    supervisor_is_alive,
)
from .ids import new_proc_id
from .logs import proc_log_path
from .models import (
    ACTIVE_PROC_STATUSES,
    COMMAND_PROC_KIND,
    PROC_LIFECYCLE_NAMED_PROC,
    TERMINAL_PROC_STATUSES,
    Proc,
    ProcReserve,
    ProcStopRequest,
)
from .names import (
    NamedProcNameError,
    qualify_named_proc_name,
)
from .request import (
    ProcSubmitRequest,
    proc_request_fingerprint,
    request_sidecar_payload,
)
from .runtime import (
    cut_off_age_seconds,
    proc_operation_request_path,
    proc_operation_result_path,
    proc_request_sidecar_path,
    write_json_atomic,
)
from .service_meta import SERVICE_HOST_ORIGIN
from .settlement import (
    is_named_proc_row,
    observed_command_has_exited,
    settle_named_proc,
)
from .spawn import (
    DetachedSupervisor,
    SupervisorSpawnError,
    spawn_detached_supervisor,
    terminate_supervisor,
    wait_for_start_acknowledgement,
    write_launch_barrier,
)
from .store import get_proc, read_procs, request_proc_stop, reserve_proc

log = logging.getLogger(__name__)

_UNCLAIMED_GRACE_SECONDS = 60.0
_STOP_WAIT_SECONDS = 15.0
_LAUNCH_SETTLE_SECONDS = 8.0
_POLL_SECONDS = 0.05

SUPERVISOR_LOSS_MESSAGE = "supervisor exited without reporting"
REBOOT_LOSS_MESSAGE = (
    "proc supervisor belongs to a previous boot; command outcome is unknown"
)


class ProcSubmitError(RuntimeError):
    """A proc could not be validated or its supervisor could not be started."""


class ProcControlError(RuntimeError):
    """A durable proc could not be found or controlled."""


def submit_proc_request(
    request: ProcSubmitRequest,
    *,
    after_spawn: Callable[[DetachedSupervisor], None] | None = None,
    after_ack: Callable[[Proc], None] | None = None,
) -> Proc:
    """Reserve a named proc and launch its detached supervisor.

    *after_spawn* runs as soon as the detached supervisor reports its real
    pid, before waiting for its startup acknowledgement.  *after_ack* runs
    after the supervisor proves it is alive and before the launch barrier is
    released, so callers can take a workspace claim (or
    other start-side work) without letting the command start first.
    """
    argv = _validated_argv(request.argv)
    cwd = str(_validated_cwd(request.cwd))
    if request.kind != COMMAND_PROC_KIND:
        request = replace(request, kind=COMMAND_PROC_KIND)
    from sase.legacy_xprompt_names import prompt_proc_origin_matches

    if prompt_proc_origin_matches(request.origin):
        proc_name = _standalone_proc_name(request.proc_name)
    else:
        proc_name = _qualified_proc_name(request.proc_name)
    if proc_name != request.proc_name:
        request = replace(request, proc_name=proc_name)
    proc_id = request.proc_id or new_proc_id()
    log_path = str(request.log_path or proc_log_path(proc_id))
    fingerprint = proc_request_fingerprint(request, proc_id=proc_id, cwd=cwd, argv=argv)
    reserved_by = request.reserved_by or _default_reserved_by()
    created_at = _utc_timestamp()
    try:
        outcome = reserve_proc(
            ProcReserve(
                proc_id=proc_id,
                label=request.label,
                kind=request.kind,
                argv=argv,
                cwd=cwd,
                project=request.project,
                workspace_num=request.workspace_num,
                session_id=request.session_id,
                session_label=request.session_label,
                origin=request.origin,
                cl_name=request.cl_name,
                tags=sorted(set(request.tags)),
                created_at=created_at,
                log_path=log_path,
                log_owner=request.log_owner,
                proc_name=proc_name,
                proc_role=request.proc_role,
                concurrency_keys=list(request.concurrency_keys),
                request_fingerprint=fingerprint,
                reserved_by=reserved_by,
                timeout_seconds=request.timeout_seconds,
                idle_timeout_seconds=request.idle_timeout_seconds,
                prompt_proc=(
                    dict(request.prompt_proc)
                    if request.prompt_proc is not None
                    else None
                ),
                service=request.service,
            )
        )
    except Exception as exc:
        raise ProcSubmitError(f"could not record proc: {_one_line(exc)}") from exc

    if outcome.replayed:
        return outcome.proc

    if request.operation:
        request = _with_operation_paths(request, proc_id=outcome.proc.proc_id)
        _write_operation_request(request)

    write_json_atomic(
        proc_request_sidecar_path(outcome.proc.proc_id),
        request_sidecar_payload(
            request,
            proc_id=outcome.proc.proc_id,
            argv=argv,
            cwd=cwd,
            log_path=log_path,
            fingerprint=fingerprint,
        ),
    )
    return _launch_reserved(
        outcome.proc,
        fingerprint=fingerprint,
        after_spawn=after_spawn,
        after_ack=after_ack,
    )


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


def _save_stop_request(
    proc: Proc, *, requested_by: str | None, reason: str
) -> Exception | None:
    """Save who asked *proc* to stop; return why that failed, if it did."""
    try:
        request_proc_stop(
            ProcStopRequest(
                proc_id=proc.proc_id,
                requested_by=requested_by or _default_reserved_by(),
                requested_at=_utc_timestamp(),
                reason=reason,
            )
        )
    except Exception as exc:  # noqa: BLE001 - the caller decides what it means.
        return exc
    return None


def _stop_failed_start(proc: Proc, supervisor: DetachedSupervisor) -> None:
    """Stop the supervisor of a start that failed, after recording the stop."""
    unsaved = _save_stop_request(proc, requested_by=None, reason="failed start")
    if unsaved is not None:
        # It may also have settled already. Either way it must not keep running.
        log.warning(
            "Stopping proc %s without a saved request: %s", proc.proc_id, unsaved
        )
    terminate_supervisor(supervisor)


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
    unsaved = _save_stop_request(proc, requested_by=requested_by, reason="stop")
    current = _current_stop_owner(proc)
    if current.status in TERMINAL_PROC_STATUSES:
        return current
    if current.status == "settling" or observed_command_has_exited(current):
        return _wait_or_resume_settlement(current)
    if unsaved is not None:
        if must_record:
            raise ProcControlError(
                f"the stop of proc {proc.proc_id} could not be recorded, so nothing "
                f"was signalled: {_one_line(unsaved)}"
            ) from unsaved
        log.warning(
            "Stopping proc %s without a saved request: %s", proc.proc_id, unsaved
        )
    if supervisor_from_previous_boot(current.supervisor_id):
        return _reconcile_named_proc(current)
    if not supervisor_is_alive(current.pid, current.supervisor_id):
        return _reconcile_named_proc(current)
    assert current.pid is not None
    try:
        os.kill(current.pid, signal.SIGTERM)
    except ProcessLookupError:
        return _reconcile_named_proc(current)
    except PermissionError as exc:
        raise ProcControlError(
            f"permission denied killing proc {current.proc_id}"
        ) from exc
    if unsaved is None:
        finished = _wait_for_terminal(current.proc_id, timeout=_STOP_WAIT_SECONDS)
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
        return _reconcile_named_proc(current, stop_was_asked_for=True)
    finished = _wait_for_terminal(current.proc_id, timeout=2.0)
    return finished or _wait_or_resume_settlement(get_proc(current.proc_id) or current)


def _wait_for_supervisor_exit(proc: Proc, *, timeout: float) -> Proc | None:
    """Wait until *proc*'s supervisor is gone; return its row if that is terminal."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and supervisor_is_alive(
        proc.pid, proc.supervisor_id
    ):
        time.sleep(_POLL_SECONDS)
    latest = get_proc(proc.proc_id)
    terminal = latest is not None and latest.status in TERMINAL_PROC_STATUSES
    return latest if terminal else None


def _wait_or_resume_settlement(current: Proc) -> Proc:
    """A late stop must leave a live writer and its frozen result alone."""
    if supervisor_is_alive(current.pid, current.supervisor_id):
        finished = _wait_for_terminal(current.proc_id, timeout=_STOP_WAIT_SECONDS)
        if finished is not None:
            return finished
        current = get_proc(current.proc_id) or current
        if supervisor_is_alive(current.pid, current.supervisor_id):
            return current
    return _reconcile_named_proc(current)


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
        finished = _reconcile_named_proc(current)
        if finished.status in TERMINAL_PROC_STATUSES:
            reconciled.append(finished)
    return reconciled


def _reconcile_named_proc(proc: Proc, *, stop_was_asked_for: bool = False) -> Proc:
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


def _launch_reserved(
    proc: Proc,
    *,
    fingerprint: str,
    after_spawn: Callable[[DetachedSupervisor], None] | None = None,
    after_ack: Callable[[Proc], None] | None = None,
) -> Proc:
    try:
        supervisor = spawn_detached_supervisor(proc.proc_id)
    except SupervisorSpawnError as exc:
        message = f"could not start proc supervisor: {_one_line(exc)}"
        settle_named_proc(
            proc.proc_id,
            supervisor_id=_starter_supervisor_id(),
            status="error",
            message=message,
            termination_reason="launch-failure",
        )
        raise ProcSubmitError(message) from exc

    if after_spawn is not None:
        try:
            after_spawn(supervisor)
        except Exception as exc:
            _raise_start_hook_error(proc, supervisor, exc)

    ack_error = wait_for_start_acknowledgement(proc.proc_id, supervisor)
    if ack_error is not None:
        _stop_failed_start(proc, supervisor)
        _wait_for_terminal(proc.proc_id, timeout=_LAUNCH_SETTLE_SECONDS)
        _settle_failed_start(get_proc(proc.proc_id) or proc, ack_error)
        raise ProcSubmitError(ack_error)

    current = get_proc(proc.proc_id) or proc
    if after_ack is not None:
        try:
            after_ack(current)
        except Exception as exc:
            _raise_start_hook_error(current, supervisor, exc)

    try:
        write_launch_barrier(proc.proc_id, request_fingerprint=fingerprint)
    except OSError as exc:
        _stop_failed_start(proc, supervisor)
        message = f"could not release proc launch barrier: {_one_line(exc)}"
        settle_named_proc(
            proc.proc_id,
            supervisor_id=_starter_supervisor_id(),
            status="error",
            message=message,
            termination_reason="launch-failure",
        )
        raise ProcSubmitError(message) from exc

    return get_proc(proc.proc_id) or proc


def _raise_start_hook_error(
    proc: Proc,
    supervisor: DetachedSupervisor,
    exc: Exception,
) -> NoReturn:
    """Terminate and settle a supervisor whose caller start hook failed."""
    _stop_failed_start(proc, supervisor)
    _wait_for_terminal(proc.proc_id, timeout=_LAUNCH_SETTLE_SECONDS)
    message = (
        str(exc)
        if isinstance(exc, ProcSubmitError)
        else f"could not finish proc start: {_one_line(exc)}"
    )
    _settle_failed_start(get_proc(proc.proc_id) or proc, message)
    if isinstance(exc, ProcSubmitError):
        raise exc
    raise ProcSubmitError(message) from exc


def _settle_failed_start(current: Proc, message: str) -> None:
    """Record a launch failure unless the supervisor already owns the settlement.

    A terminated supervisor that began settling has frozen its own observation,
    and a launch-failure observation would conflict with it. On a loaded host
    that settlement can outlast ``_LAUNCH_SETTLE_SECONDS``; the live supervisor
    still finishes it, and reconciliation settles the row if it dies first.
    """
    if current.status in TERMINAL_PROC_STATUSES or current.status == "settling":
        return
    settle_named_proc(
        current.proc_id,
        supervisor_id=current.supervisor_id or _starter_supervisor_id(),
        status="error",
        message=message,
        termination_reason="launch-failure",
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


def _wait_for_terminal(proc_id: str, *, timeout: float) -> Proc | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = get_proc(proc_id)
        if current is not None and current.status in TERMINAL_PROC_STATUSES:
            return current
        time.sleep(_POLL_SECONDS)
    current = get_proc(proc_id)
    if current is not None and current.status in TERMINAL_PROC_STATUSES:
        return current
    return None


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
        time.sleep(_POLL_SECONDS)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _standalone_proc_name(proc_name: str | None) -> str | None:
    raw = None if proc_name is None else proc_name.strip()
    if not raw:
        return None
    from sase.core.agent_launch_facade import validate_standalone_named_proc_name

    try:
        validate_standalone_named_proc_name(raw)
    except Exception as exc:
        raise ProcSubmitError(str(exc)) from exc
    return raw


def _qualified_proc_name(proc_name: str | None) -> str | None:
    raw = None if proc_name is None else proc_name.strip()
    if not raw:
        return None
    try:
        return qualify_named_proc_name(raw)
    except NamedProcNameError as exc:
        raise ProcSubmitError(str(exc)) from exc


def _with_operation_paths(
    request: ProcSubmitRequest, *, proc_id: str
) -> ProcSubmitRequest:
    from sase.ops.models import OPERATION_ENV, REQUEST_ENV, RESULT_ENV

    request_path = str(request.request_path or proc_operation_request_path(proc_id))
    result_path = str(request.result_path or proc_operation_result_path(proc_id))
    env = dict(request.env) if request.env is not None else {}
    env.setdefault(REQUEST_ENV, request_path)
    env.setdefault(RESULT_ENV, result_path)
    env.setdefault(OPERATION_ENV, request.operation or "")
    gate_run_id = _gate_answer_run_id(request)
    if gate_run_id is not None:
        env.setdefault(SASE_GATE_RUN_ID_ENV, gate_run_id)
    return replace(
        request,
        request_path=request_path,
        result_path=result_path,
        env=env,
    )


def _gate_answer_run_id(request: ProcSubmitRequest) -> str | None:
    """Return the gate id a ``gate.answer`` proc decides, if it names one.

    Every SASE path that runs a gate decision as a proc (the detached
    ``sase gate answer``, ACE's ``--no-detach`` submissions, and the
    handoff-reconcile auto-resume) submits ``sase gate answer --id <id>``
    under the ``gate.answer`` operation. Marking it here, once, makes every
    such decision run gate-owned without each caller remembering to.
    """
    from sase.ops.names import GATE_ANSWER

    if request.operation != GATE_ANSWER:
        return None
    argv = [str(part) for part in request.argv]
    for index, part in enumerate(argv):
        if part in ("--id", "-i") and index + 1 < len(argv) and argv[index + 1]:
            return argv[index + 1]
        if part.startswith("--id=") and len(part) > len("--id="):
            return part[len("--id=") :]
    return None


def _write_operation_request(request: ProcSubmitRequest) -> None:
    from sase.ops import DurableOperationRequest, write_operation_request

    assert request.operation is not None
    assert request.request_path is not None
    write_operation_request(
        request.request_path,
        DurableOperationRequest(
            operation=request.operation,
            payload=dict(request.operation_payload or {}),
        ),
    )


def _validated_argv(argv: Sequence[str]) -> list[str]:
    command = [str(part) for part in argv]
    if not command or not command[0]:
        raise ProcSubmitError("proc command must contain a non-empty argv")
    return command


def _validated_cwd(cwd: str | Path) -> Path:
    path = Path(cwd).expanduser()
    if not path.is_dir():
        raise ProcSubmitError(f"proc cwd is not an existing directory: {path}")
    return path.resolve()


def _default_reserved_by() -> str:
    return (
        os.environ.get("SASE_AGENT")
        or os.environ.get("SASE_AGENT_NAME")
        or f"proc-service:{os.getpid()}"
    )


def _starter_supervisor_id() -> str:
    return f"starter-{supervisor_identity_token(os.getpid())}"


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


def _utc_timestamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _one_line(value: object) -> str:
    return " ".join(str(value).splitlines()) or type(value).__name__


__all__ = [
    "ProcControlError",
    "ProcSubmitError",
    "REBOOT_LOSS_MESSAGE",
    "SUPERVISOR_LOSS_MESSAGE",
    "reconcile_named_procs",
    "stop_named_proc",
    "submit_proc_request",
]
