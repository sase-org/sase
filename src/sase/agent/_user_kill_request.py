"""Interactive user-kill requests and background escalation."""

from __future__ import annotations

import os
import signal
import threading
import time
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from sase.agent._user_kill_intent import (
    record_user_kill_result,
    target_identity_is_verified,
    write_user_kill_intent,
)
from sase.agent._user_kill_tree import (
    gate_protected_result,
    terminate_agent_processes,
)
from sase.agent._user_kill_types import (
    DEFAULT_TERMINATE_GRACE_SECONDS,
    POLL_INTERVAL_SECONDS,
    AgentTerminationResult,
    Killpg,
    SleepFn,
    TimeFn,
)
from sase.agent.gate_kill_guard import GateKillGuard, load_gate_kill_guard
from sase.agent.process_tree import (
    ProcessRow,
    children_file_descendants,
    descendants_of,
    process_is_running,
    read_process_table,
    shielded_pids,
)

_IMMEDIATE_ESCALATION_GRACE_SECONDS = 0.5


def _signal_immediately(
    pid: int,
    *,
    artifacts_dir: str | Path | None,
    marker_path: str | None,
    killpg: Killpg,
    guard: GateKillGuard | None = None,
    table: Mapping[int, ProcessRow] | None = None,
) -> AgentTerminationResult:
    """Send the interactive stage's single SIGTERM to the agent's group.

    A gate-owned root signals nothing (``gate_protected``). When gate-owned
    processes share the root's group, the group is signalled member by member
    so they are left alone.
    """
    pgid = pid
    if not target_identity_is_verified(pid, artifacts_dir=artifacts_dir):
        result = AgentTerminationResult(
            True, "identity_mismatch", pid, pgid, marker_path=marker_path
        )
        record_user_kill_result(marker_path, result)
        return result
    guard = guard or load_gate_kill_guard(None, artifacts_dir=artifacts_dir)
    if guard.protects(pid):
        result = gate_protected_result(pid, marker_path=marker_path)
        record_user_kill_result(marker_path, result)
        return result
    protected, table = _protected_near(pid, guard, table=table)
    member_result: AgentTerminationResult | None = None
    try:
        if protected:
            member_result = _signal_members(
                pid,
                marker_path=marker_path,
                protected=protected,
                table=table,
                guard=guard,
            )
        else:
            killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        member_result = _signal_members(
            pid,
            marker_path=marker_path,
            protected=protected,
            table=table,
            guard=guard,
        )
    except PermissionError as exc:
        result = AgentTerminationResult(
            False,
            "permission_denied",
            pid,
            pgid,
            marker_path=marker_path,
            error=str(exc) or "permission denied",
        )
        record_user_kill_result(marker_path, result)
        return result
    if member_result is not None and member_result.status != "killed":
        record_user_kill_result(marker_path, member_result)
        return member_result

    initial = AgentTerminationResult(True, "killed", pid, pgid, marker_path=marker_path)
    record_user_kill_result(marker_path, initial)
    return initial


def _protected_near(
    pid: int,
    guard: GateKillGuard,
    *,
    table: Mapping[int, ProcessRow] | None = None,
) -> tuple[frozenset[int], Mapping[int, ProcessRow]]:
    """Return protected members and the process snapshot used to find them.

    A group signal reaches reparented siblings as well as descendants, so the
    safety check and a possible per-PID fallback must use one process-table
    snapshot. ``GateKillGuard`` caches each ownership result for this pass.
    """
    if table is None:
        table = read_process_table()
    group = [member for member, row in table.items() if row.pgid == pid]
    descendants = (
        descendants_of([pid], table) if table else children_file_descendants(pid) or []
    )
    candidates = [*group, *descendants]
    protected = frozenset(member for member in candidates if guard.protects(member))
    return protected, table


def _signal_members(
    pid: int,
    *,
    marker_path: str | None,
    protected: frozenset[int] = frozenset(),
    table: Mapping[int, ProcessRow] | None = None,
    guard: GateKillGuard | None = None,
) -> AgentTerminationResult:
    """SIGTERM a pid one member at a time: itself, its group, and its tree.

    Used when ``killpg`` cannot be: a pid with no process group of its own
    makes ``killpg`` raise ``ProcessLookupError`` even though the process is
    alive (so the pid is re-checked before the group failure is believed),
    and a group that shares members with a gate must not be signalled as a
    whole. *protected* pids, everything below them, and the calling process
    and its ancestors are skipped.
    """
    if not process_is_running(pid):
        return AgentTerminationResult(
            True, "already_stopped", pid, pid, marker_path=marker_path
        )
    table = table or read_process_table()
    if guard is not None:
        protected = protected | frozenset(
            member
            for member, row in table.items()
            if row.pgid == pid and guard.protects(member)
        )
    skip = protected | (shielded_pids(table) - {pid})
    group = [
        member
        for member, row in table.items()
        if row.pgid == pid and member != pid and member not in skip
    ]
    tree = [pid, *group, *descendants_of([pid, *group], table, skip=skip)]
    for target in dict.fromkeys(tree):
        try:
            os.kill(target, signal.SIGTERM)
        except ProcessLookupError:
            continue
        except PermissionError as exc:
            if target == pid:
                return AgentTerminationResult(
                    False,
                    "permission_denied",
                    pid,
                    pid,
                    marker_path=marker_path,
                    error=str(exc) or "permission denied",
                )
    return AgentTerminationResult(True, "killed", pid, pid, marker_path=marker_path)


def escalate_user_kill_in_background(
    pid: int,
    *,
    artifacts_dir: str | Path | None,
    marker_path: str | Path | None = None,
    grace_seconds: float = DEFAULT_TERMINATE_GRACE_SECONDS,
) -> threading.Thread:
    """Run :func:`terminate_agent_processes` on a daemon thread.

    The thread dies with its process, so it is only a fallback for callers that
    could not hand termination to a durable proc.
    """
    thread = threading.Thread(
        target=terminate_agent_processes,
        args=(pid,),
        kwargs={
            "artifacts_dir": artifacts_dir,
            "grace_seconds": grace_seconds,
            "marker_path": marker_path,
        },
        name=f"sase-user-kill-{pid}",
        daemon=True,
    )
    thread.start()
    return thread


def request_user_kill(
    pid: int,
    *,
    artifacts_dir: str | Path | None,
    source: str,
    reason: str | None = None,
    wait: bool = True,
    background: bool = False,
    grace_seconds: float | None = None,
    poll_interval: float = POLL_INTERVAL_SECONDS,
    killpg: Killpg = os.killpg,
    sleep_fn: SleepFn = time.sleep,
    monotonic_fn: TimeFn = time.monotonic,
    bead_cancel: Mapping[str, Any] | None = None,
) -> AgentTerminationResult:
    """Write user-kill intent, then terminate the agent.

    With ``wait=True`` this runs the full verified termination and blocks
    until the process set is dead or *grace_seconds* plus the post-kill window
    have elapsed. With ``wait=False`` it only sends the immediate SIGTERM; add
    ``background=True`` to also escalate on a daemon thread. Neither
    ``wait=False`` form verifies anything, so callers must hand the rest to a
    durable stage.

    A request that cannot be saved does not hold up the stop. The result then
    has ``request_saved=False``, and the caller has to tell the person.

    *bead_cancel* holds what the marker says about a canceled bead's stop. The
    runner relies on that marker, so nothing is signalled if it could not be
    written (``intent_failed``).
    """
    table = read_process_table()
    guard = load_gate_kill_guard(table, artifacts_dir=artifacts_dir)
    if guard.protects(pid):
        return gate_protected_result(pid, marker_path=None)

    marker_path = write_user_kill_intent(
        artifacts_dir,
        pid=pid,
        source=source,
        reason=reason,
        bead_cancel=bead_cancel,
    )
    if marker_path is None and bead_cancel is not None:
        return AgentTerminationResult(
            False,
            "intent_failed",
            pid,
            pid,
            error="the stop could not be recorded, so nothing was signalled",
        )
    request_saved = marker_path is not None or artifacts_dir is None
    if wait:
        result = terminate_agent_processes(
            pid,
            artifacts_dir=artifacts_dir,
            grace_seconds=(
                DEFAULT_TERMINATE_GRACE_SECONDS
                if grace_seconds is None
                else grace_seconds
            ),
            poll_interval=poll_interval,
            marker_path=marker_path,
            killpg=killpg,
            sleep_fn=sleep_fn,
            monotonic_fn=monotonic_fn,
        )
        return result if request_saved else replace(result, request_saved=False)
    result = _signal_immediately(
        pid,
        artifacts_dir=artifacts_dir,
        marker_path=str(marker_path) if marker_path is not None else None,
        killpg=killpg,
        guard=guard,
        table=table,
    )
    if background and result.success and result.status == "killed":
        escalate_user_kill_in_background(
            pid,
            artifacts_dir=artifacts_dir,
            marker_path=marker_path,
            grace_seconds=(
                _IMMEDIATE_ESCALATION_GRACE_SECONDS
                if grace_seconds is None
                else grace_seconds
            ),
        )
    return result if request_saved else replace(result, request_saved=False)


__all__ = [
    "escalate_user_kill_in_background",
    "request_user_kill",
]
