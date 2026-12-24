"""What a monitor's command may have left running after the monitor ended.

A supervisor waits for the command it started, not for that command's children.
A child that ignores the stop therefore outlives the monitor, and can still
write to its workspace.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sase.agent.process_tree import (
    proc_available,
    process_environ,
    read_process_table,
)
from sase.monitor_interrupt import clear_group, group_is_empty

#: Every command gets one of these from its supervisor, and its children
#: inherit it. It tells them from strangers that got a recycled group ID.
_COMMAND_ENV_VARS = ("SASE_PROC_ID", "SASE_MONITOR_ID")


def command_group(
    artifacts_dir: str, meta: Mapping[str, Any]
) -> tuple[bool, int | None]:
    """Return whether the command may have started, and its process group."""
    from sase.procs.runtime import proc_go_path
    from sase.procs.settlement import is_named_proc_row
    from sase.procs.store import get_proc

    from .transaction import monitor_go_path

    monitor_id = str(meta.get("monitor_id") or "")
    proc = get_proc(monitor_id)
    if proc is not None and is_named_proc_row(proc):
        # Until the command starts, the row holds the supervisor's own group.
        pgid = proc.pgid if proc.pgid != proc.pid else None
        return pgid is not None or proc_go_path(monitor_id).exists(), pgid
    raw = meta.get("monitor_pgid")
    pgid = raw if isinstance(raw, int) and not isinstance(raw, bool) else None
    return pgid is not None or monitor_go_path(artifacts_dir).exists(), pgid


def leftover_pids(artifacts_dir: str, meta: Mapping[str, Any]) -> tuple[int, ...]:
    """Return what still runs in the command's process group. Signals nothing."""
    _started, pgid = command_group(artifacts_dir, meta)
    if pgid is None or pgid <= 1:
        return ()
    if not proc_available():
        return () if group_is_empty(pgid, wait_seconds=0) else (pgid,)
    return tuple(
        sorted(
            row.pid
            for row in read_process_table().values()
            if row.pgid == pgid
            and not row.is_dead
            and _was_started_by(row.pid, meta.get("monitor_id"))
        )
    )


def end_leftovers(artifacts_dir: str, meta: Mapping[str, Any]) -> tuple[int, ...]:
    """End what the command left running, and return what survived that.

    Call it only for a monitor that is over and had to stop.
    """
    if not leftover_pids(artifacts_dir, meta):
        return ()
    _started, pgid = command_group(artifacts_dir, meta)
    if pgid is not None:
        clear_group(pgid)
    return leftover_pids(artifacts_dir, meta)


def joined_run_error(meta: Mapping[str, Any], *, stop: bool) -> str | None:
    """Explain why a joined tool run may still be running, if it may.

    The run belongs to another process, outside the monitor's own group. The
    join worker asks it to stop, but a monitor stopped before it started never
    had one. With *stop*, a run that still goes on is stopped here.
    """
    run_id = meta.get("monitor_tool_run_id")
    if (
        not isinstance(run_id, str)
        or not run_id.strip()
        or meta.get("monitor_tool_run_joined") is not True
    ):
        return None
    from sase.procs.runner import kill_proc
    from sase.tool._control_shared import is_settled, load_run

    try:
        run = load_run(run_id)
        if stop and not is_settled(run) and run.get("owner_kind") == "proc":
            # Not through ``sase tool stop``: that stops a joined run by
            # stopping its monitor, which is waiting for this very answer.
            kill_proc(str(run.get("owner_id")))
            run = load_run(run_id)
        settled = is_settled(run)
    except Exception:  # noqa: BLE001 - an unreadable run is not proven stopped.
        settled = False
    if not settled:
        return f"tool run {run_id} may still be running"
    pgid = run.get("child_pgid")
    if isinstance(pgid, int) and pgid > 1 and not group_is_empty(pgid):
        return f"some processes of tool run {run_id} are still running (group {pgid})"
    return None


def _was_started_by(pid: int, monitor_id: object) -> bool:
    environ = process_environ(pid) or {}
    return any(environ.get(name) == monitor_id for name in _COMMAND_ENV_VARS)


__all__ = [
    "command_group",
    "end_leftovers",
    "joined_run_error",
    "leftover_pids",
]
