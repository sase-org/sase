"""Best-effort Proc phase updates for the current ``agent.drain`` operation."""

from __future__ import annotations

from collections.abc import Callable
import os

from sase.ops.models import OPERATION_ENV, PROC_ID_ENV
from sase.ops.names import AGENT_DRAIN


def drain_proc_phase_sink() -> Callable[[str], None] | None:
    """Return a phase writer for the supervising ``agent.drain`` proc, if any.

    Writes only when this process is the current ``AGENT_DRAIN`` operation with
    a supervisor Proc ID. Manual CLI drains and unrelated procs are skipped.
    """
    proc_id = os.environ.get(PROC_ID_ENV, "").strip()
    operation = os.environ.get(OPERATION_ENV, "").strip()
    if not proc_id or operation != AGENT_DRAIN:
        return None
    try:
        from sase.procs.store import get_proc

        proc = get_proc(proc_id)
    except Exception:
        return None
    if proc is None or not proc.supervisor_id:
        return None

    def _sink(phase: str) -> None:
        try:
            from sase.procs.store import update_proc

            update_proc(proc_id, phase=phase or None)
        except Exception:
            return

    return _sink
