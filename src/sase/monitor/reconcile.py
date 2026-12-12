"""Dead-supervisor reconciliation for monitor agent-session members.

Decides which monitors a dead supervisor left behind, and settles the ones that
were still running. :mod:`sase.monitor.settlement_recovery` finishes the ones
that died partway through settling.
"""

from __future__ import annotations

import json
import os
import signal
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sase.axe.agent_meta import write_agent_meta_atomic
from sase.core.agent_artifact_index_lifecycle import (
    update_agent_artifact_index_for_marker_mutation,
)
from sase.core.agent_scan_wire import AgentArtifactRecordWire
from sase.core.process_identity import current_boot_time_utc
from sase.continuation_capture import persist_monitor_result_best_effort
from sase.logs._bounded import log_file_lock
from sase.procs.models import ProcStoreSnapshot
from sase.procs.store import read_proc_snapshot

from ._proc_adapter_projection import named_proc_is_settling_monitor, named_proc_owns
from .diagnostics import (
    assemble_diagnostic_manifest,
    diagnostic_manifest_path,
    freeze_retained_log_metadata,
    retained_log_metadata_path,
)
from .identity import supervisor_is_alive
from .logs import append_monitor_log_bytes, monitor_log_path
from .marker_files import read_monitor_marker_files
from .models import TERMINAL_MONITOR_STATES, MonitorRecord, MonitorState
from .output import OutputCapture
from .transaction import MONITOR_START_ACK_TIMEOUT_SECONDS, monitor_lane_lock_path

_DEAD_SUPERVISOR_ERROR = "monitor supervisor died without reporting"
_LOST_SUPERVISOR_ERROR = (
    "monitor supervisor belongs to a previous boot; command outcome is unknown"
)
_UNREPORTED_SUPERVISOR_ERROR = (
    "monitor supervisor never reported a process id; command outcome is unknown"
)

#: How long a start may take before a missing supervisor pid means it died.
#: Derived, so it always outlasts the start's own acknowledgement timeout.
_STARTUP_GRACE_SECONDS = 3 * MONITOR_START_ACK_TIMEOUT_SECONDS

_RECONCILE_KILL_GRACE_SECONDS = 5.0
_RECONCILE_KILL_POLL_SECONDS = 0.05
_PROC_BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")

GetMonitor = Callable[[str, str], MonitorRecord | None]


def should_reconcile_dead_supervisor(
    record: MonitorRecord,
    *,
    snapshot: ProcStoreSnapshot | None = None,
) -> bool:
    """Return whether a dead supervisor left *record* for someone else to settle.

    *record* must come from the member's own markers, not from a proc-store
    projection. State, start time, and process liveness are checked before the
    proc store is read, and a settled monitor is rejected with no I/O at all.
    """
    if record.monitor_state == "running":
        if record.pid is not None:
            return _supervisor_is_gone(record) and not named_proc_owns(
                record.monitor_id, snapshot=snapshot
            )
        if record.settled:
            return False
    elif record.monitor_state not in TERMINAL_MONITOR_STATES:
        # ``staged`` and ``held`` monitors have no supervisor to lose, and an
        # unrecognized state is never safe to settle.
        return False
    elif _is_fully_settled(record):
        return False
    return _supervisor_is_gone(record) and not named_proc_is_settling_monitor(
        record.monitor_id, snapshot=snapshot
    )


def reconcile_dead_supervisor(
    record: MonitorRecord,
    *,
    get_monitor: GetMonitor,
) -> MonitorRecord:
    """Settle *record* if its supervisor died first; return its current state."""
    updated, _finished = _reconcile_dead_supervisor(record, get_monitor=get_monitor)
    return updated


def reconcile_dead_supervisors_for_records(
    records: Iterable[AgentArtifactRecordWire],
    *,
    get_monitor: GetMonitor,
    snapshot: ProcStoreSnapshot | None = None,
) -> list[MonitorRecord]:
    """Settle the monitors in *records* whose supervisor died first.

    Returns only the monitors that are fully settled afterwards, whether by this
    pass or by a concurrent one. One left for a hijack or for a later pass is not
    reported, so a caller that refreshes on every result does not refresh forever.
    """
    procs = snapshot if snapshot is not None else read_proc_snapshot()
    reconciled: list[MonitorRecord] = []
    for wire_record in records:
        try:
            record = MonitorRecord.from_record(wire_record)
        except ValueError:
            continue
        if not should_reconcile_dead_supervisor(record, snapshot=procs):
            continue
        updated, finished = _reconcile_dead_supervisor(record, get_monitor=get_monitor)
        if finished:
            reconciled.append(updated)
    return reconciled


def _reconcile_dead_supervisor(
    record: MonitorRecord,
    *,
    get_monitor: GetMonitor,
) -> tuple[MonitorRecord, bool]:
    """Return the current record, and whether it is now fully settled."""
    if not record.lane:
        return record, False
    finished = False
    # A start holds this lock until the supervisor's pid is recorded, and every
    # reconciler holds it for the whole settlement, so the re-check below never
    # sees either one halfway through.
    with log_file_lock(monitor_lane_lock_path(record.project_name, record.lane)):
        markers = read_monitor_marker_files(record.project_name, record.artifacts_dir)
        if markers is not None:
            candidate = _with_liveness_fallback(markers, record)
            if _is_fully_settled(candidate):
                finished = True
            # Reads the proc store afresh: the caller's snapshot may predate
            # the wait for the lock.
            elif should_reconcile_dead_supervisor(candidate):
                finished = _settle_dead_supervisor_locked(candidate)
        current = get_monitor(record.project_name, record.artifacts_dir)
    return (current if current is not None else record), finished


def _settle_dead_supervisor_locked(record: MonitorRecord) -> bool:
    """Settle *record* under its lane lock; return whether that finished."""
    meta = _read_meta(record.artifacts_dir)
    if meta is None:
        return False
    if record.monitor_state == "running":
        # A member whose markers never named a state only reads as running.
        if meta.get("monitor_state") != "running":
            return False
        return _settle_running_monitor_locked(record, meta)
    from .settlement_recovery import recover_unfinished_settlement

    return recover_unfinished_settlement(
        record, meta, from_earlier_boot=_is_from_earlier_boot(record)
    )


def _settle_running_monitor_locked(record: MonitorRecord, meta: dict[str, Any]) -> bool:
    """Settle a monitor that was still running when its supervisor died."""
    # Monitor settlement loads here rather than at module import: it pulls in
    # the follow-up/LLM-provider graph (~600 modules), and the always-on
    # stale-running sweep imports this module every few seconds but almost
    # never finds a dead supervisor to settle.
    from .settlement import settle_claim_and_followup
    from .settlement_recovery import (
        close_out_settlement,
        save_monitor_chat,
        write_settled_markers,
    )

    monitor_state: MonitorState = "failed"
    error = _DEAD_SUPERVISOR_ERROR
    if record.pid is None:
        monitor_state = "lost"
        error = _UNREPORTED_SUPERVISOR_ERROR
    elif _is_pre_reboot_monitor(record):
        monitor_state = "lost"
        error = _LOST_SUPERVISOR_ERROR
    if monitor_state != "lost":
        kill_error = _kill_monitor_process_group(record.pgid)
        if kill_error:
            error = f"{error}; {kill_error}"

    capture = _capture_existing_output(record.artifacts_dir)
    _append_reconcile_log_line(record.artifacts_dir, capture, error)

    stopped_at = datetime.now(UTC).isoformat()
    elapsed_seconds = _elapsed_seconds(meta, stopped_at)

    meta["monitor_state"] = monitor_state
    meta["monitor_output_truncated"] = capture.truncated
    meta["stopped_at"] = stopped_at
    monitor_id = str(meta.get("monitor_id") or record.monitor_id or "monitor")
    diagnostic_manifest = assemble_diagnostic_manifest(
        record.artifacts_dir,
        monitor_id=monitor_id,
        complete=False,
    )
    retained_log = freeze_retained_log_metadata(
        record.artifacts_dir,
        output_path=monitor_log_path(record.artifacts_dir),
        monitor_id=monitor_id,
        retention=None,
    )
    meta["monitor_diagnostic_manifest_path"] = str(
        diagnostic_manifest_path(record.artifacts_dir)
    )
    meta["monitor_diagnostic_manifest_ref"] = diagnostic_manifest.get("manifest_ref")
    meta["monitor_retained_log_metadata_path"] = str(
        retained_log_metadata_path(record.artifacts_dir)
    )
    meta["monitor_retained_log_ref"] = retained_log.get("log_ref")
    persist_monitor_result_best_effort(
        artifacts_dir=record.artifacts_dir,
        meta=meta,
        monitor_state=monitor_state,
        exit_code=None,
        elapsed_seconds=elapsed_seconds,
        stopped_at=stopped_at,
        diagnostic_manifest=diagnostic_manifest,
        retained_log=retained_log,
        timeout_kind=None,
        project_name=record.project_name,
        update_meta=False,
    )
    write_agent_meta_atomic(
        record.artifacts_dir,
        meta,
        index_updater=update_agent_artifact_index_for_marker_mutation,
    )

    response_path = save_monitor_chat(record, meta, capture)

    followup_settlement = settle_claim_and_followup(
        record.artifacts_dir,
        meta,
        monitor_state=monitor_state,
        exit_code=None,
        elapsed_seconds=elapsed_seconds,
        capture=capture,
        timeout_kind=None,
        project_name=record.project_name,
        transfer_from_pid=record.pid,
    )
    if getattr(followup_settlement, "hijack_handled", False):
        hijack_settled = bool(getattr(followup_settlement, "hijack_settled", False))
        if hijack_settled:
            close_out_settlement(
                record.artifacts_dir,
                project_name=record.project_name,
                monitor_state=monitor_state,
                settled_at=stopped_at,
                hijack_id=followup_settlement.hijack_id,
            )
        return hijack_settled

    write_settled_markers(
        record.artifacts_dir,
        meta,
        project_name=record.project_name,
        monitor_state=monitor_state,
        exit_code=None,
        elapsed_seconds=elapsed_seconds,
        response_path=response_path,
        error=error,
        followup_error=followup_settlement.error,
    )
    close_out_settlement(
        record.artifacts_dir,
        project_name=record.project_name,
        monitor_state=monitor_state,
        settled_at=stopped_at,
    )
    return True


def _is_fully_settled(record: MonitorRecord) -> bool:
    """Return whether every settlement write for *record* has landed."""
    return (
        record.monitor_state in TERMINAL_MONITOR_STATES
        and record.settled
        and not record.workflow_open
    )


def _supervisor_is_gone(record: MonitorRecord) -> bool:
    """Return whether nothing is left that could still settle *record*."""
    if record.pid is None:
        return _startup_window_has_passed(record)
    return _is_pre_reboot_monitor(record) or not supervisor_is_alive(
        record.pid, record.supervisor_identity
    )


def _startup_window_has_passed(record: MonitorRecord) -> bool:
    """Return whether a supervisor that never reported a pid never will."""
    if record.started_at is None:
        return False
    if _utc_now() - record.started_at >= timedelta(seconds=_STARTUP_GRACE_SECONDS):
        return True
    return _started_before_boot(record)


def _is_from_earlier_boot(record: MonitorRecord) -> bool:
    """Return whether *record*'s supervisor ran before the last restart."""
    if _recorded_boot_id(record.supervisor_identity) is not None:
        return _is_pre_reboot_monitor(record)
    return _started_before_boot(record)


def _started_before_boot(record: MonitorRecord) -> bool:
    boot_time = current_boot_time_utc()
    return (
        record.started_at is not None
        and boot_time is not None
        and record.started_at < boot_time
    )


def _is_pre_reboot_monitor(record: MonitorRecord) -> bool:
    recorded = _recorded_boot_id(record.supervisor_identity)
    current = _current_boot_id()
    return bool(recorded and current and recorded != current)


def _with_liveness_fallback(
    current: MonitorRecord,
    original: MonitorRecord,
) -> MonitorRecord:
    if current.pid is not None:
        return current
    return replace(
        current,
        pid=original.pid,
        pgid=current.pgid if current.pgid is not None else original.pgid,
        supervisor_identity=current.supervisor_identity or original.supervisor_identity,
    )


def _current_boot_id() -> str | None:
    """Return the current Linux boot id, or ``None`` when unavailable."""
    try:
        boot_id = _PROC_BOOT_ID_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return boot_id or None


def _recorded_boot_id(recorded_identity: str | None) -> str | None:
    """Return the boot-id component of a recorded process identity."""
    if not recorded_identity:
        return None
    boot_id, separator, _start_ticks = recorded_identity.partition(":")
    if not separator:
        return None
    return boot_id or None


def _kill_monitor_process_group(pgid: int | None) -> str | None:
    if pgid is None:
        return "no process group was recorded"
    if pgid <= 0:
        return f"refusing to signal invalid process group {pgid}"
    if pgid == os.getpgrp():
        return f"refusing to signal current process group {pgid}"

    _signal_process_group(pgid, signal.SIGTERM)
    deadline = time.monotonic() + _RECONCILE_KILL_GRACE_SECONDS
    while time.monotonic() < deadline:
        if not _process_group_exists(pgid):
            return None
        time.sleep(_RECONCILE_KILL_POLL_SECONDS)
    _signal_process_group(pgid, signal.SIGKILL)
    return None


def _signal_process_group(pgid: int, signum: int) -> None:
    try:
        os.killpg(pgid, signum)
    except (ProcessLookupError, PermissionError):
        pass


def _process_group_exists(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _capture_existing_output(artifacts_dir: str) -> OutputCapture:
    capture = OutputCapture()
    path = monitor_log_path(artifacts_dir)
    for candidate in (path.with_name(f"{path.name}.1"), path):
        try:
            data = candidate.read_bytes()
        except OSError:
            continue
        capture.append_bytes(data)
    return capture


def _append_reconcile_log_line(
    artifacts_dir: str,
    capture: OutputCapture,
    message: str,
) -> None:
    encoded = f"{message.rstrip()}\n".encode("utf-8", errors="replace")
    capture.append_bytes(encoded)
    try:
        append_monitor_log_bytes(monitor_log_path(artifacts_dir), encoded)
    except OSError:
        pass


def _elapsed_seconds(meta: Mapping[str, object], stopped_at: str) -> float:
    started_at = meta.get("run_started_at")
    if isinstance(started_at, str) and started_at:
        try:
            start = datetime.fromisoformat(started_at)
            stop = datetime.fromisoformat(stopped_at)
        except ValueError:
            return 0.0
        if start.tzinfo is None:
            start = start.replace(tzinfo=UTC)
        if stop.tzinfo is None:
            stop = stop.replace(tzinfo=UTC)
        return max(0.0, (stop - start).total_seconds())
    return 0.0


def _read_meta(artifacts_dir: str) -> dict[str, Any] | None:
    try:
        with open(
            os.path.join(artifacts_dir, "agent_meta.json"), encoding="utf-8"
        ) as f:
            meta = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    return meta if isinstance(meta, dict) else None


def _utc_now() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "reconcile_dead_supervisor",
    "reconcile_dead_supervisors_for_records",
    "should_reconcile_dead_supervisor",
]
