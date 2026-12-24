"""Forward or escalate one stranded leaf for the escalation chop."""

from __future__ import annotations

from typing import Any

from sase.agent.bead_cancel import canceled_work
from sase.agent.escalation_facts import EscalationFacts
from sase.agent.escalation_ledger import (
    EpisodeAlreadyReserved,
    apply_incident_event,
    incident_by_id,
    stamp_event,
)
from sase.agent.escalation_strand_facts import concrete_strand_recovery_decision
from sase.core.stranded_work_facade import StrandedWorkVerdict
from sase.scripts._escalation_chop_common import Counts
from sase.scripts._escalation_chop_transitions import finish_failure, launch_reserved


def forward_restranded(
    verdict: StrandedWorkVerdict,
    *,
    counts: Counts,
) -> bool:
    """Stop another rung when an escalated successor itself re-strands."""
    if not verdict.last_turn_artifact_dir:
        return False
    from sase.agent.escalation_lineage import read_escalation_lineage

    lineage = read_escalation_lineage(verdict.last_turn_artifact_dir)
    if lineage is None or lineage.trigger != "strand":
        return False
    incident = incident_by_id(lineage.incident_id)
    if incident is None or incident.get("state") != "launched":
        return False
    from sase.agent.strand_escalation_launch import already_escalated_reason

    rung = str(incident.get("to_rung") or "unknown")
    apply_incident_event(
        stamp_event(
            {
                "event": "forward",
                "incident_id": lineage.incident_id,
                "category": "stranded",
                "reason": already_escalated_reason(rung),
            }
        ),
        current=incident,
    )
    counts.forwarded += 1
    return True


def reserve_and_launch(
    project: str,
    verdict: StrandedWorkVerdict,
    eligibility: dict[str, Any],
    facts: EscalationFacts,
    *,
    counts: Counts,
    now: float,
) -> bool:
    if canceled_work(project, verdict.bead_id) is not None:
        counts.skipped += 1
        return False
    decision = concrete_strand_recovery_decision(facts)
    if decision is None:
        counts.skipped += 1
        counts.warnings.append(
            f"{project}/{verdict.bead_id}: no concrete model at the strand floor"
        )
        return False
    episode_key = eligibility.get("episode_key")
    if not isinstance(episode_key, dict):
        counts.skipped += 1
        return False
    from sase.agent.strand_escalation_launch import reserve_strand_escalation_incident

    decision_for_reserve = dict(decision)
    if not decision_for_reserve.get("to_rung"):
        decision_for_reserve["to_rung"] = facts.policy.get("floors", {}).get("strand")
    try:
        incident = reserve_strand_escalation_incident(
            project,
            bead_id=verdict.bead_id,
            stranded_since=verdict.since,
            last_turn=verdict.last_turn or "unknown",
            last_turn_artifact_dir=verdict.last_turn_artifact_dir,
            cause=verdict.reason or "kept",
            episode_key=episode_key,
            decision=decision_for_reserve,
            predecessor=verdict.last_turn or "unknown",
            stranded_assignee=verdict.owner,
            session=verdict.session,
        )
    except EpisodeAlreadyReserved:
        counts.skipped += 1
        return False
    counts.reserved += 1
    try:
        launch_reserved(incident, counts=counts)
    except Exception as exc:  # noqa: BLE001 - failed launch restores the boundary.
        finish_failure(
            str(incident["incident_id"]),
            f"launch submission failed: {exc}",
            stopped=False,
            counts=counts,
            now=now,
        )
        return counts.submission_attempts > 0
    return True
