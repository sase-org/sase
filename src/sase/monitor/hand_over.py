"""Hand a command that a restart cut off over to its follow-up agent.

This is what the recovery after a restart does with each such command, once it
has decided about it. It shares every step with ``sase monitor resume``: the
delivery receipts make sure that only one agent starts, whoever asks and however
often. See :mod:`sase.monitor.restart_loss` for the rest of the story.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sase.axe.run_agent_exec_markers import write_done_marker_and_update_index
from sase.turns.settlement import stamp_turn_finished_at

from ._proc_adapter_helpers import read_meta
from .launch_evidence import FollowupLaunchEvidence, followup_launch_evidence
from .models import MonitorRecord
from .restart_loss import (
    end_wait_for_recovery,
    followup_starter,
    was_lost_to_restart,
)
from .resume import MonitorResumeError, resume_monitor
from .transaction import monitor_lane_lock_path


def hand_over(project_name: str, artifacts_dir: str) -> str | None:
    """Start the follow-up agent of a cut-off command, and return its name.

    An agent that already started is found again. Raises
    :class:`~sase.monitor.resume.MonitorResumeError` if none can start.
    """
    record = _settled_record(project_name, artifacts_dir)
    if not was_lost_to_restart(read_meta(artifacts_dir, record.monitor_id)):
        raise MonitorResumeError("the restart did not cut its command off after all")
    return resume_monitor(record).agent_name


def hand_over_evidence(project_name: str, artifacts_dir: str) -> FollowupLaunchEvidence:
    """Return what shows that the follow-up agent of a command was started."""
    return followup_launch_evidence(
        artifacts_dir, read_meta(artifacts_dir), project_name=project_name
    )


def leave_to_person(project_name: str, artifacts_dir: str) -> None:
    """Stop holding the workspace for an agent that the recovery will not start.

    Does nothing unless the monitor still waits for the recovery. A person can
    start the agent later all the same. If one was launched and nothing shows
    that it began, it is locked out first, so that the person's is the only one.
    """
    from sase.logs._bounded import log_file_lock

    from .settlement import settle_interrupted_launch, settle_restart_loss

    meta = read_meta(artifacts_dir)
    if followup_starter(meta) != "recovery":
        return
    lane = str(meta.get("agent_session") or "")
    with log_file_lock(monitor_lane_lock_path(project_name, lane)):
        meta = read_meta(artifacts_dir)
        if followup_starter(meta) != "recovery":
            return
        evidence = followup_launch_evidence(
            artifacts_dir, meta, project_name=project_name
        )
        if evidence.verdict == "starting":
            return
        interrupted = settle_interrupted_launch(
            artifacts_dir, meta, evidence, project_name=project_name
        )
        if interrupted is None:
            settle_restart_loss(
                artifacts_dir, meta, project_name=project_name, recovery_declined=True
            )
        _update_result(artifacts_dir, meta)
        # Last, so that a crash before this repeats the steps above.
        end_wait_for_recovery(
            artifacts_dir, launched=meta.get("monitor_followup_outcome") == "launched"
        )


def _update_result(artifacts_dir: str, meta: dict[str, Any]) -> None:
    """Repeat in the monitor's result what its metadata says about the follow-up."""
    try:
        done = json.loads(Path(artifacts_dir, "done.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # It is not settled yet, and gets its result from the metadata.
        return
    for field in (
        "monitor_followup_agent",
        "monitor_followup_outcome",
        "monitor_followup_error",
        "monitor_followup_canceled_reason",
    ):
        done.pop(field, None)
        if meta.get(field):
            done[field] = meta[field]
    stamp_turn_finished_at(done)
    write_done_marker_and_update_index(artifacts_dir, done, create_parents=False)


def _settled_record(project_name: str, artifacts_dir: str) -> MonitorRecord:
    """Return the monitor, after settling it if nobody has done so yet."""
    from sase.procs.submission import reconcile_named_procs

    from .reconcile import reconcile_dead_supervisor
    from .store import read_monitor_marker

    record = read_monitor_marker(project_name, artifacts_dir)
    if record is not None and not record.settled:
        monitor_id = record.monitor_id
        reconcile_named_procs(match=lambda row: row.proc_id == monitor_id)
        record = read_monitor_marker(project_name, artifacts_dir)
    if record is not None and not record.settled:
        record = reconcile_dead_supervisor(record, get_monitor=read_monitor_marker)
    if record is None or not record.settled:
        raise MonitorResumeError("its monitor cannot be settled")
    return record


__all__ = ["hand_over", "hand_over_evidence", "leave_to_person"]
