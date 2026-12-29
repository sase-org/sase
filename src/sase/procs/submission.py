"""Typed named-proc submission over the Rust lifecycle and detached supervisor.

Stopping and reconciling named procs live in private sibling modules; their
public names are re-exported here.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import NoReturn

from sase.env_contracts import SASE_GATE_RUN_ID_ENV

from ._submission_reconcile import (
    REBOOT_LOSS_MESSAGE,
    SUPERVISOR_LOSS_MESSAGE,
    named_proc_needs_reconciliation,
    reconcile_named_procs,
)
from ._submission_shared import (
    default_reserved_by,
    one_line,
    save_stop_request,
    utc_timestamp,
    wait_for_terminal,
)
from ._submission_stop import ProcControlError, stop_named_proc
from .identity import supervisor_identity_token
from .ids import new_proc_id
from .logs import proc_log_path
from .models import (
    COMMAND_PROC_KIND,
    TERMINAL_PROC_STATUSES,
    Proc,
    ProcReserve,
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
    proc_operation_request_path,
    proc_operation_result_path,
    proc_request_sidecar_path,
    write_json_atomic,
)
from .settlement import settle_named_proc
from .spawn import (
    DetachedSupervisor,
    SupervisorSpawnError,
    spawn_detached_supervisor,
    terminate_supervisor,
    wait_for_start_acknowledgement,
    write_launch_barrier,
)
from .store import get_proc, reserve_proc

log = logging.getLogger(__name__)

_LAUNCH_SETTLE_SECONDS = 8.0


class ProcSubmitError(RuntimeError):
    """A proc could not be validated or its supervisor could not be started."""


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
    reserved_by = request.reserved_by or default_reserved_by()
    created_at = utc_timestamp()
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
        raise ProcSubmitError(f"could not record proc: {one_line(exc)}") from exc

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
        message = f"could not start proc supervisor: {one_line(exc)}"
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
        wait_for_terminal(proc.proc_id, timeout=_LAUNCH_SETTLE_SECONDS)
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
        message = f"could not release proc launch barrier: {one_line(exc)}"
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
    wait_for_terminal(proc.proc_id, timeout=_LAUNCH_SETTLE_SECONDS)
    message = (
        str(exc)
        if isinstance(exc, ProcSubmitError)
        else f"could not finish proc start: {one_line(exc)}"
    )
    _settle_failed_start(get_proc(proc.proc_id) or proc, message)
    if isinstance(exc, ProcSubmitError):
        raise exc
    raise ProcSubmitError(message) from exc


def _stop_failed_start(proc: Proc, supervisor: DetachedSupervisor) -> None:
    """Stop the supervisor of a start that failed, after recording the stop."""
    unsaved = save_stop_request(proc, requested_by=None, reason="failed start")
    if unsaved is not None:
        # It may also have settled already. Either way it must not keep running.
        log.warning(
            "Stopping proc %s without a saved request: %s", proc.proc_id, unsaved
        )
    terminate_supervisor(supervisor)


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


def _starter_supervisor_id() -> str:
    return f"starter-{supervisor_identity_token(os.getpid())}"


__all__ = [
    "ProcControlError",
    "ProcSubmitError",
    "REBOOT_LOSS_MESSAGE",
    "SUPERVISOR_LOSS_MESSAGE",
    "named_proc_needs_reconciliation",
    "reconcile_named_procs",
    "stop_named_proc",
    "submit_proc_request",
]
