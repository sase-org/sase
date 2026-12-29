"""Durable launch-admission coordinator over the Rust journal planner.

The coordinator is infrastructure owned by a launch-request bundle: it is not
a named proc, agent, or Agents-tab row. Waiting never claims runners, proc
records, or provider capacity. Project-scoped conditions briefly claim a
prepared operational workspace for the predicate only; eligible AgentUnits
still dispatch through the established agent launch path after that claim is
released.

The on-disk journal lives in ``launch_admission_store``, the in-process
driver in ``launch_admission_engine``, and wait resolution plus unit
dispatch in ``launch_admission_runtime``.
"""

from __future__ import annotations

import fcntl
import os
import signal
import threading
import time
from dataclasses import replace
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from sase.agent.launch_project_scope import launch_project_scope
from sase.agent.launch_admission_engine import (
    AdmissionEngine,
    AdmissionProgress,
    request_safe_inputs,
    request_project_file,
    request_source_cwd,
    typed_plan_from_request,
)
from sase.agent.launch_admission_runtime import (
    ConditionEvaluator,
    UnitDispatcher,
    WaitResolver,
)
from sase.agent.launch_hold import (
    LaunchHoldError,
    pre_arm_typed_plan_holds,
    reanchor_pending_unit_holds,
)
from sase.agent.launch_admission_store import (
    ADMISSION_DIRNAME,
    COORDINATOR_ENV,
    COORDINATOR_LOG_FILENAME,
    CANCEL_FILENAME,
    LOCK_FILENAME,
    POLL_SECONDS,
    RECEIPT_FILENAME,
    START_ACK_TIMEOUT_SECONDS,
    STARTED_FILENAME,
    STOP_KILL_SECONDS,
    STOP_TERM_SECONDS,
    admission_dir,
    append_coordinator_log,
    live_coordinator_pid,
    read_journal,
    read_json,
    write_sidecar,
)
from sase.agent.launch_types import AgentLaunchResult
from sase.agent.launch_request_types import ApprovedLaunchDispatchResult
from sase.core.agent_launch_wire import (
    LaunchAdmissionSummaryWire,
    LaunchPlanWire,
    LaunchUnitWire,
    ProcUnitWire,
)
from sase.core.atomic_json import write_json_marker_atomic
from sase.agent.launch_request_types import LaunchRequestError


@launch_project_scope()
def dispatch_typed_launch_request(
    response_dir: Path,
    data: Mapping[str, Any],
    *,
    until_blocked: bool = True,
    wait_resolver: WaitResolver | None = None,
    condition_evaluator: ConditionEvaluator | None = None,
    agent_dispatcher: UnitDispatcher | None = None,
    proc_dispatcher: UnitDispatcher | None = None,
    spawn_coordinator: bool = True,
    cancelled: Callable[[], bool] | None = None,
    pause_requested: Callable[[], bool] | None = None,
) -> ApprovedLaunchDispatchResult:
    """Admit an approved typed plan, detaching only when waits remain.

    Holds the per-request bundle admission lock for pre-arm and engine
    progress. Inner lock order is ``runner_slots.lock`` then the hold store.
    """

    from sase.agent.launch_configured import (
        check_reviewed_projects,
        preflight_projects,
        typed_projects,
    )
    from sase.project_tags import ProjectTagError

    plan = typed_plan_from_request(data)
    try:
        check_reviewed_projects(data)
        preflight_projects(typed_projects(plan))
    except ProjectTagError as exc:
        raise LaunchRequestError("invalid_request", "typed_plan", str(exc)) from exc
    request_id = str(data.get("request_id") or "")
    root = admission_dir(response_dir)
    lock_path = root / LOCK_FILENAME
    root.mkdir(parents=True, exist_ok=True)
    agent_dispatcher = agent_dispatcher or _agent_dispatcher_for_request(
        data, response_dir
    )
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            write_sidecar(root, data, plan)
            try:
                pre_arm_typed_plan_holds(root, plan, request_id)
            except LaunchHoldError as exc:
                raise LaunchRequestError("invalid_request", "hold", str(exc)) from exc
            engine = AdmissionEngine(
                plan=plan,
                admission_dir=root,
                request_id=request_id,
                wait_resolver=wait_resolver,
                condition_evaluator=condition_evaluator,
                agent_dispatcher=agent_dispatcher,
                proc_dispatcher=proc_dispatcher,
                cancelled=lambda: (
                    (cancelled is not None and cancelled())
                    or _request_cancelled(root, data)
                    or _outer_chop_batch_cancelled(data)
                ),
                pause_requested=pause_requested or (lambda: False),
                project_file=request_project_file(data),
                source_cwd=request_source_cwd(data),
                safe_inputs=request_safe_inputs(data),
            )
            progress = engine.run(until_blocked=until_blocked)
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    if (
        not progress.complete
        and not progress.paused
        and pause_requested is not None
        and pause_requested()
    ):
        progress = replace(progress, paused=True)

    if (
        spawn_coordinator
        and not progress.complete
        and not progress.paused
        and not _request_cancelled(root, data)
    ):
        from sase.agent.launch_admission_coordinator import start_detached_coordinator

        start_detached_coordinator(response_dir)
    elif progress.complete and _should_notify_admission_complete(data, plan, progress):
        _notify_admission_complete(request_id, progress, root / RECEIPT_FILENAME)
    return _dispatch_result(request_id, progress)


def run_coordinator_in_bundle(
    response_dir: Path,
    *,
    cancelled: Callable[[], bool] | None = None,
    pause_requested: Callable[[], bool] | None = None,
) -> AdmissionProgress:
    """Reconcile and finish an approved bundle as the detached coordinator."""

    from sase.agent.launch_request_response import read_launch_request

    data = read_launch_request(response_dir)
    plan = typed_plan_from_request(data)
    agent_dispatcher = _agent_dispatcher_for_request(data, response_dir)
    root = admission_dir(response_dir)
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / LOCK_FILENAME
    stop = cancelled or (lambda: False)
    pause = pause_requested or (lambda: False)
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            request_id = str(data.get("request_id") or "")
            reanchor_pending_unit_holds(root, plan, request_id, pid=os.getpid())
            from sase.core.process_identity import process_identity_token

            from sase.core.code_swap_epoch import current_swap_generation

            swap_generation = current_swap_generation()
            write_json_marker_atomic(
                root / STARTED_FILENAME,
                {
                    "pid": os.getpid(),
                    "request_id": request_id,
                    "plan_digest": plan.content_digest,
                    "started_at_unix": time.time(),
                    "process_identity": process_identity_token(os.getpid()),
                    "swap_generation": swap_generation,
                },
            )
            append_coordinator_log(
                root,
                "boot",
                request_id=request_id,
                swap_generation=swap_generation,
            )
            engine = AdmissionEngine(
                plan=plan,
                admission_dir=root,
                request_id=str(data.get("request_id") or ""),
                cancelled=lambda: (
                    stop()
                    or _request_cancelled(root, data)
                    or _outer_chop_batch_cancelled(data)
                ),
                pause_requested=pause,
                agent_dispatcher=agent_dispatcher,
                project_file=request_project_file(data),
                source_cwd=request_source_cwd(data),
                safe_inputs=request_safe_inputs(data),
            )
            progress = engine.run(until_blocked=False)
            if progress.paused:
                append_coordinator_log(
                    root,
                    "paused",
                    request_id=request_id,
                    swap_generation=swap_generation,
                    reason="swap_guard_or_skew",
                )
            else:
                append_coordinator_log(
                    root,
                    "exit",
                    request_id=request_id,
                    swap_generation=swap_generation,
                    complete=progress.complete,
                )
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    # A paused exit is a safe-boundary stop for re-exec, not completion: it
    # never notifies and never marks the outer chop batch paused.
    if progress.complete and _should_notify_admission_complete(data, plan, progress):
        _notify_admission_complete(
            str(data.get("request_id") or ""),
            progress,
            root / RECEIPT_FILENAME,
        )
    return progress


def cancel_units_of_canceled_beads(
    response_dir: Path, *, bead_stores: Mapping[str, Path] | None = None
) -> bool:
    """Cancel the units of an unattended bundle whose bead a person canceled.

    Starts nothing, and leaves the bundle's other units queued. Returns
    ``False`` without a change while another process admits the bundle: it
    looks for canceled beads itself. *bead_stores* names the bead store to read
    for a project whose usual checkout may lag.
    """
    from sase.agent.launch_request_response import read_launch_request

    data = read_launch_request(response_dir)
    plan = typed_plan_from_request(data)
    root = admission_dir(response_dir)
    with (root / LOCK_FILENAME).open("a+", encoding="utf-8") as lock_file:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        AdmissionEngine(
            plan=plan,
            admission_dir=root,
            request_id=str(data.get("request_id") or ""),
            bead_stores=bead_stores or {},
        ).cancel_units_of_canceled_beads()
    return True


def coordinator_code_stale(response_dir: Path) -> bool:
    """Whether the live coordinator booted on pre-swap code.

    A live coordinator is stale when its ``started.json`` lacks
    ``swap_generation`` (it booted before swap tracking), or when it records
    an older generation than the last completed swap once the post-swap grace
    window has passed. A coordinator that is not live is never stale.
    """

    root = admission_dir(response_dir)
    if live_coordinator_pid(response_dir) is None:
        return False
    started = read_json(root / STARTED_FILENAME)
    if not isinstance(started, dict):
        return False
    recorded = started.get("swap_generation")
    if isinstance(recorded, bool) or not isinstance(recorded, int):
        return True
    try:
        from sase.core.code_swap_epoch import (
            current_swap_generation,
            seconds_since_last_swap,
        )

        current = current_swap_generation()
    except Exception:  # noqa: BLE001 - a probe must never break its caller
        return False
    if recorded >= current:
        return False
    try:
        age = seconds_since_last_swap()
    except Exception:  # noqa: BLE001 - a bad stamp reads as stale
        return True
    # Mirror ``CODE_SWAP_GRACE_SECONDS`` (120s): a coordinator that just
    # outlived a swap gets time to pause and re-exec before batch list flags
    # it.
    if age is not None and abs(age) <= 120.0:
        return False
    return True


def stop_launch_admission(response_dir: Path) -> None:
    """Escalate SIGTERM then SIGKILL against a live admission coordinator."""

    pid = live_coordinator_pid(response_dir)
    if pid is None:
        return
    _escalate_pid(pid)


def cancel_typed_launch_request(
    response_dir: Path,
    *,
    reason: str = "launch request cancelled",
) -> dict[str, Any]:
    """Persist cancellation, then wait for its journal to become non-dispatchable."""
    from sase.agent.launch_request_response import read_launch_request
    from sase.core.atomic_json import write_json_marker_atomic

    data = read_launch_request(response_dir)
    request_id = str(data.get("request_id") or "")
    plan = typed_plan_from_request(data)
    root = admission_dir(response_dir)
    root.mkdir(parents=True, exist_ok=True)
    marker = root / CANCEL_FILENAME
    existing = read_json(marker)
    cancellation = {
        "schema_version": 1,
        "request_id": request_id,
        "plan_digest": plan.content_digest,
        "reason": str(reason),
        "requested_at_unix": time.time(),
    }
    if marker.exists() and existing is None:
        raise LaunchRequestError(
            "invalid_request",
            str(marker),
            "cancellation marker is unreadable or malformed",
        )
    if existing is not None and (
        existing.get("schema_version") != 1
        or existing.get("request_id") != request_id
        or existing.get("plan_digest") != plan.content_digest
    ):
        raise LaunchRequestError(
            "invalid_request",
            str(marker),
            "cancellation marker belongs to a different launch request",
        )
    if existing is None:
        write_json_marker_atomic(marker, cancellation)
    progress = run_coordinator_in_bundle(response_dir)
    from sase.core.agent_launch_facade import reconcile_admission_journal

    states = reconcile_admission_journal(read_journal(root))
    request_state = next(
        (str(state.get("phase")) for state in states.values() if state.get("phase")),
        "unknown",
    )
    return {
        "request_id": request_id,
        "state": request_state,
        "cancel_requested": True,
        "admission_complete": progress.complete,
        "summary": progress.summary,
    }


def install_coordinator_signal_flag() -> Callable[[], bool]:
    cancelled = threading.Event()

    def _handle(signum: int, frame: object) -> None:
        del signum, frame
        cancelled.set()

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, _handle)
        signal.signal(signal.SIGINT, _handle)
    return cancelled.is_set


def _format_admission_summary(summary: LaunchAdmissionSummaryWire) -> str:
    return (
        f"{summary.total} total, {summary.eligible} eligible, "
        f"{summary.launched} launched, {summary.skipped} skipped, "
        f"{summary.condition_errors} condition error(s), "
        f"{summary.launch_errors} launch error(s)"
    )


def _dispatch_result(
    request_id: str,
    progress: AdmissionProgress,
) -> ApprovedLaunchDispatchResult:
    return ApprovedLaunchDispatchResult(
        request_id=request_id,
        results=list(progress.results),
        summary=progress.summary,
        unit_results=progress.unit_results,
        plan_digest=str(progress.receipt.get("plan_digest") or ""),
        admission_complete=progress.complete,
        paused=progress.paused,
    )


def _request_cancelled(root: Path, data: Mapping[str, Any]) -> bool:
    path = root / CANCEL_FILENAME
    marker = read_json(path)
    if marker is None:
        if path.exists():
            raise LaunchRequestError(
                "invalid_request",
                str(path),
                "cancellation marker is unreadable or malformed",
            )
        return False
    try:
        plan = typed_plan_from_request(data)
    except Exception as exc:  # noqa: BLE001 - corrupt request must fail closed
        raise LaunchRequestError(
            "invalid_request", str(root / CANCEL_FILENAME), str(exc)
        ) from exc
    if (
        marker.get("schema_version") != 1
        or marker.get("request_id") != str(data.get("request_id") or "")
        or marker.get("plan_digest") != plan.content_digest
    ):
        raise LaunchRequestError(
            "invalid_request",
            str(root / CANCEL_FILENAME),
            "cancellation marker belongs to a different launch request",
        )
    return True


def _outer_chop_batch_cancelled(data: Mapping[str, Any]) -> bool:
    """Honor durable AXE cancellation even if its bundle marker write failed."""
    try:
        from sase.axe.chop_typed_admission import (
            chop_batch_cancelled_for_typed_request,
        )

        return chop_batch_cancelled_for_typed_request(data)
    except ImportError:
        return False


def _agent_dispatcher_for_request(
    data: Mapping[str, Any], response_dir: Path
) -> UnitDispatcher | None:
    from sase.agent.hijack.recovery_admission import (
        is_hijack_recovery_typed_request,
        make_hijack_recovery_agent_dispatcher,
    )

    if is_hijack_recovery_typed_request(data):
        return make_hijack_recovery_agent_dispatcher(data, bundle_dir=response_dir)
    from sase.axe.chop_typed_admission import (
        is_axe_chop_typed_request,
        make_axe_chop_agent_dispatcher,
    )

    if is_axe_chop_typed_request(data):
        dispatcher = make_axe_chop_agent_dispatcher(data, bundle_dir=response_dir)
        if dispatcher is not None:
            return dispatcher

        def _missing_metadata(
            unit: LaunchUnitWire,
            fingerprint: str,
        ) -> tuple[bool, str | None, str | None, list[AgentLaunchResult]]:
            del fingerprint
            return (
                False,
                None,
                f"missing AXE job dispatch metadata for {unit.logical_id}",
                [],
            )

        return _missing_metadata
    from sase.agent.launch_admission_runtime import make_approved_agent_dispatcher

    return make_approved_agent_dispatcher(
        data, admission_dir=admission_dir(response_dir)
    )


def _should_notify_admission_complete(
    data: Mapping[str, Any],
    plan: LaunchPlanWire,
    progress: AdmissionProgress,
) -> bool:
    try:
        from sase.agent.hijack.recovery_admission import (
            is_hijack_recovery_typed_request,
        )

        if is_hijack_recovery_typed_request(data):
            return False
        from sase.axe.chop_typed_admission import is_axe_chop_typed_request

        if is_axe_chop_typed_request(data):
            return False
    except Exception:
        return True
    if _is_clean_proc_only_admission(plan, progress):
        return False
    return True


def _is_clean_proc_only_admission(
    plan: LaunchPlanWire,
    progress: AdmissionProgress,
) -> bool:
    unit_count = len(plan.units)
    if unit_count == 0:
        return False
    if not all(isinstance(unit.payload, ProcUnitWire) for unit in plan.units):
        return False
    summary = progress.summary
    if (
        not progress.complete
        or summary.total != unit_count
        or summary.eligible != unit_count
        or summary.launched != unit_count
        or summary.skipped != 0
        or summary.condition_errors != 0
        or summary.launch_errors != 0
        or len(progress.unit_results) != unit_count
    ):
        return False
    return all(result.outcome == "launched" for result in progress.unit_results)


def _notify_admission_complete(
    request_id: str,
    progress: AdmissionProgress,
    receipt_path: Path,
) -> None:
    try:
        from sase.notifications.senders import notify_workflow_complete

        notify_workflow_complete(
            sender="launch.admission",
            cl_name=None,
            success=(
                progress.summary.condition_errors == 0
                and progress.summary.launch_errors == 0
            ),
            notes=[
                f"Launch admission finished for `{request_id}`",
                _format_admission_summary(progress.summary),
            ],
            extra_files=[str(receipt_path)],
            tags=["launch"],
        )
    except Exception:
        return


def _escalate_pid(pid: int) -> None:
    if pid == os.getpid():
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    deadline = time.monotonic() + STOP_TERM_SECONDS
    while time.monotonic() < deadline:
        if not _pid_is_running(pid):
            return
        time.sleep(POLL_SECONDS)
    try:
        os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        return
    kill_deadline = time.monotonic() + STOP_KILL_SECONDS
    while time.monotonic() < kill_deadline:
        if not _pid_is_running(pid):
            return
        time.sleep(POLL_SECONDS)


def _pid_is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        state = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").split()[2]
    except (OSError, IndexError):
        return True
    return state != "Z"


__all__ = [
    "ADMISSION_DIRNAME",
    "COORDINATOR_ENV",
    "COORDINATOR_LOG_FILENAME",
    "STARTED_FILENAME",
    "START_ACK_TIMEOUT_SECONDS",
    "admission_dir",
    "cancel_typed_launch_request",
    "cancel_units_of_canceled_beads",
    "coordinator_code_stale",
    "dispatch_typed_launch_request",
    "install_coordinator_signal_flag",
    "run_coordinator_in_bundle",
    "stop_launch_admission",
]
