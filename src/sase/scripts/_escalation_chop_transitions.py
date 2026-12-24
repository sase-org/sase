"""Boundary, failure, and launch transitions for escalation incidents."""

from __future__ import annotations

from typing import Any

from sase.agent.bead_cancel import canceled_start, canceled_work
from sase.agent.escalation_ledger import (
    cancel_incident,
    fail_incident,
    incident_by_id,
    launch_incident,
)
from sase.scripts._escalation_chop_common import Counts


def publish_boundary(incident: dict[str, Any], *, now: float) -> bool:
    """Publish a stable human boundary for a failed or stopped incident."""
    from sase.agent.escalation_publish import (
        PublishedBoundary,
        publish_withheld_boundary,
    )

    incident_id = str(incident.get("incident_id") or "").strip()
    if not incident_id:
        return False
    state = str(incident.get("state") or "")
    reason = str(incident.get("reason") or "successor failed").strip()
    headline = (
        "escalation stopped" if state == "cancelled" else f"escalation failed: {reason}"
    )
    result = publish_withheld_boundary(incident, headline=headline, now=now)
    return isinstance(result, PublishedBoundary) and result.created


def finish_failure(
    incident_id: str,
    reason: str,
    *,
    stopped: bool,
    counts: Counts,
    now: float,
) -> None:
    transition = (
        cancel_incident(incident_id, reason)
        if stopped
        else fail_incident(incident_id, reason)
    )
    if transition is None:
        return
    incident = transition.get("incident")
    if not isinstance(incident, dict):
        incident = incident_by_id(incident_id)
    if incident is None:
        return
    if stopped:
        counts.cancelled += 1
    else:
        counts.failed += 1
    if _work_was_canceled(incident):
        # The boundary would ask a person about work they already canceled.
        return
    if incident.get("state") in {"failed", "cancelled"} and publish_boundary(
        incident, now=now
    ):
        counts.boundaries += 1


def _work_was_canceled(incident: dict[str, Any]) -> bool:
    """Return whether a person canceled the bead the incident was recovering."""
    payload = incident.get("payload")
    if not isinstance(payload, dict):
        return False
    project, bead_id = payload.get("project"), payload.get("bead_id")
    if isinstance(project, str) and isinstance(bead_id, str):
        return canceled_work(project, bead_id) is not None
    predecessor = payload.get("predecessor_artifacts_dir")
    return isinstance(predecessor, str) and canceled_start(predecessor) is not None


def launch_reserved(incident: dict[str, Any], *, counts: Counts) -> bool:
    """Submit the stable proc for a reserved strand incident."""
    from sase.agent.strand_escalation_launch import (
        launch_strand_escalation,
        planned_strand_successor_name,
        strand_launch_proc_id,
    )

    payload = incident.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("reserved strand incident has no launch payload")
    project = payload.get("project")
    bead_id = payload.get("bead_id")
    last_turn = payload.get("last_turn")
    cause = payload.get("cause")
    if not isinstance(project, str) or not project.strip():
        raise ValueError("reserved strand incident is missing its project")
    if not isinstance(bead_id, str) or not bead_id.strip():
        raise ValueError("reserved strand incident is missing its bead id")
    if not isinstance(last_turn, str) or not last_turn.strip():
        raise ValueError("reserved strand incident is missing its last turn")
    if not isinstance(cause, str) or not cause.strip():
        raise ValueError("reserved strand incident has incomplete launch facts")
    counts.submission_attempts += 1
    proc = launch_strand_escalation(
        project.strip(),
        bead_id.strip(),
        incident=incident,
        last_turn=last_turn.strip(),
        cause=cause.strip(),
    )
    counts.submitted += 1
    result = launch_incident(
        incident_id=str(incident["incident_id"]),
        staged_identity=str(incident.get("staged_identity") or ""),
        launch_identity=str(
            getattr(proc, "proc_id", None)
            or strand_launch_proc_id(str(incident["incident_id"]))
        ),
        successor=planned_strand_successor_name(incident),
    )
    if result is None:
        raise RuntimeError("reserved incident disappeared after durable submission")
    return True
