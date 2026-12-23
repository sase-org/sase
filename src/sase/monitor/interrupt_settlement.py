"""Settle a monitor that someone interrupted with a bead note.

An interrupted monitor keeps the state ``stopped``. What makes it start a
follow-up agent, unlike one ended by ``sase monitor stop``, is the request saved
by :mod:`sase.monitor_interrupt`. Its settlement never runs a prepared
completion, and it starts nothing until the command's processes are known to be
gone: two writers in one workspace would be worse than a late agent.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sase.axe.agent_meta import write_agent_meta_atomic
from sase.axe.run_agent_helpers_artifacts import update_meta_field
from sase.continuation_capture.rollout import (
    monitor_continuation_records_enabled_for_meta,
)
from sase.monitor_interrupt import (
    INTERRUPT_META_FIELD,
    MonitorInterrupt,
    group_is_empty,
    load_interrupt,
    load_interrupted_group,
    unconfirmed_stop_error,
)

from ._proc_adapter_helpers import read_meta
from .outcome_policy import settlement_policy_decision, should_launch_frozen_followup

#: What a stopped monitor is called instead of the label its agent chose for a
#: command that ran to the end. The state stays ``stopped``.
_INTERRUPTED_STATUS = "INTERRUPTED"

_DEFAULT_NEXT_ACTION = "Read the change on your bead, then continue your work."

_FOLLOWUP_CLOSED_FIELD = "monitor_followup_closed"

#: Recovery already killed the group. This only waits for the kernel.
_PROBE_SECONDS = 5.0


def deciding_interrupt(
    artifacts_dir: str, meta: Mapping[str, Any], monitor_state: str
) -> MonitorInterrupt | None:
    """Return the interrupt that decides this settlement, if one does.

    ``None`` leaves the monitor to its ordinary settlement. That includes a
    command that finished before the stop arrived and has a next step of its
    own, because that follow-up already leads with the bead change.
    """
    interrupt = load_interrupt(artifacts_dir, meta.get("monitor_id"))
    if interrupt is None or monitor_state == "lost":
        return None
    if monitor_state != "stopped" and _continues_anyway(
        artifacts_dir, meta, monitor_state
    ):
        return None
    return interrupt


def record_interrupt(
    artifacts_dir: str,
    meta: dict[str, Any],
    interrupt: MonitorInterrupt,
    *,
    monitor_state: str,
) -> str | None:
    """Record the interrupt on the member; return why no agent may start.

    Writes the decision before anything acts on it, so the person waiting on
    the stop and any later recovery both see the same one.
    """
    if not _text(meta.get("monitor_next_action")):
        meta["monitor_next_action"] = _DEFAULT_NEXT_ACTION
        update_meta_field(artifacts_dir, "monitor_next_action", _DEFAULT_NEXT_ACTION)
    error = _leftover_error(artifacts_dir, meta) if monitor_state == "stopped" else None
    recorded = {
        "bead_id": interrupt.bead_id,
        "note_event_id": interrupt.note_event_id,
        "requested_by": interrupt.actor,
        "stopped": monitor_state == "stopped" and error is None,
        "error": error,
    }
    if recorded["stopped"]:
        meta["monitor_stop_status"] = _INTERRUPTED_STATUS
        update_meta_field(artifacts_dir, "monitor_stop_status", _INTERRUPTED_STATUS)
    meta[INTERRUPT_META_FIELD] = recorded
    update_meta_field(artifacts_dir, INTERRUPT_META_FIELD, recorded)
    return unconfirmed_stop_error(meta)


def close_followup(artifacts_dir: str, meta: dict[str, Any]) -> None:
    """Record that this settlement decided to start nobody.

    A monitor with no next step records no follow-up outcome, and it is marked
    settled only after the lane lock is released. Written under that lock, this
    tells an interrupt that arrives in between that it came too late. Nothing
    else reads it, so the artifact index is left for the settled marker.
    """
    meta[_FOLLOWUP_CLOSED_FIELD] = True
    live = read_meta(artifacts_dir, meta.get("monitor_id"))
    if live:
        live[_FOLLOWUP_CLOSED_FIELD] = True
        write_agent_meta_atomic(
            artifacts_dir, live, update_index=False, create_parents=False
        )


def followup_decided(meta: Mapping[str, Any]) -> bool:
    """Return whether a settlement already decided who, if anyone, starts."""
    return bool(
        meta.get("monitor_followup_outcome")
        or meta.get(_FOLLOWUP_CLOSED_FIELD)
        or meta.get("monitor_settled")
    )


def interrupt_prompt_note(meta: Mapping[str, Any], monitor_state: str) -> str | None:
    """Return what the follow-up must know about being interrupted, if it was."""
    if not isinstance(meta.get(INTERRUPT_META_FIELD), Mapping):
        return None
    sentences = []
    if monitor_state == "stopped":
        sentences.append(
            "The user stopped this command so that you would read the change above "
            "now. It did not run to the end, so its partial output proves nothing: "
            "treat whatever it was checking as unchecked."
        )
    if _text(meta.get("monitor_completion_ref")):
        sentences.append(
            "The completion you prepared did not run, so nothing was committed."
        )
    sentences.append(
        "Read the change first. The next action below was written before it, so "
        "follow the change where the two disagree."
    )
    return " ".join(sentences)


def _continues_anyway(
    artifacts_dir: str, meta: Mapping[str, Any], monitor_state: str
) -> bool:
    if not monitor_continuation_records_enabled_for_meta(meta):
        return _text(meta.get("monitor_next_action")) is not None
    return should_launch_frozen_followup(
        settlement_policy_decision(artifacts_dir, meta, monitor_state), monitor_state
    )


def _leftover_error(artifacts_dir: str, meta: Mapping[str, Any]) -> str | None:
    """Explain what may still be running, or return ``None`` when nothing is."""
    monitor_id = meta.get("monitor_id")
    recorded = load_interrupted_group(artifacts_dir, monitor_id)
    if recorded is not None:
        pgid, empty = recorded.pgid, recorded.empty
    else:
        # The supervisor died first, or the request came after its check.
        started, pgid = _command_group(artifacts_dir, meta)
        if started and pgid is None:
            return "SASE could not tell whether the command's processes ended"
        empty = pgid is None or group_is_empty(pgid, wait_seconds=_PROBE_SECONDS)
    if not empty:
        return f"some of the command's processes are still running (group {pgid})"
    return _joined_run_error(meta)


def _command_group(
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


def _joined_run_error(meta: Mapping[str, Any]) -> str | None:
    """Explain why a joined tool run may still be running, if it may.

    The run belongs to another process, outside the monitor's own group. The
    join worker asks it to stop, but a monitor interrupted before it started
    never had one.
    """
    run_id = _text(meta.get("monitor_tool_run_id"))
    if run_id is None or meta.get("monitor_tool_run_joined") is not True:
        return None
    from sase.procs.runner import kill_proc
    from sase.tool._control_shared import is_settled, load_run

    try:
        run = load_run(run_id)
        if not is_settled(run) and run.get("owner_kind") == "proc":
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


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


__all__ = [
    "close_followup",
    "deciding_interrupt",
    "followup_decided",
    "interrupt_prompt_note",
    "record_interrupt",
]
