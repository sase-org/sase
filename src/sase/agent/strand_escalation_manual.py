"""Manual stranded-work escalation for the resolve modal.

Any cause, including the backlog, may escalate once. Eligibility skips that
the chop enforces (cause allow-list, rollout cutoff, settle grace) do not
apply here. Reservation still keys the episode so the chop cannot launch a
second successor.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from sase.agent.escalation_facts import EscalationFacts, gather_escalation_facts
from sase.agent.escalation_ledger import (
    EpisodeAlreadyReserved,
    episode_key_for,
    fail_incident,
    incident_for_episode,
)
from sase.agent.escalation_lineage import read_escalation_lineage
from sase.agent.strand_escalation_launch import (
    already_escalated_reason,
    reserve_strand_escalation_incident,
    submit_reserved_strand_escalation,
)
from sase.config import get_escalation_config
from sase.core.escalation_facade import (
    CapabilityRankRequest,
    capability_rank,
    capability_rung_wire_schema_version,
    escalation_decision,
)
from sase.core.stranded_work_facade import StrandedWorkVerdict

NO_LAST_TURN_REASON = "No last turn to fork"
ALREADY_HAS_INCIDENT_REASON = "already has an incident for this episode"
AT_OR_ABOVE_FLOOR_REASON = "last turn is already at or above the floor"
NO_FLOOR_TARGET_REASON = "no floor target"


class ManualStrandEscalateDisabled(ValueError):
    """The Escalate choice is unavailable for this leaf."""


@dataclass(frozen=True, slots=True)
class _ManualStrandEscalatePlan:
    """Whether a stranded leaf may take a manual Escalate action."""

    disabled_reason: str | None
    already_escalated_rung: str | None
    strand_floor: str | None
    decision: Mapping[str, Any] | None = None
    facts: EscalationFacts | None = None
    episode_key: Mapping[str, Any] | None = None


def _rung_index(ladder: list[str], rung: object) -> int | None:
    if not isinstance(rung, str) or not rung.strip():
        return None
    try:
        return ladder.index(rung.strip())
    except ValueError:
        return None


def _target_facts(facts: EscalationFacts) -> EscalationFacts:
    """Drop pinned exemption so a human Escalate still gets a floor target."""
    policy = dict(facts.policy)
    policy["pinned"] = False
    policy["respect_pinned_models"] = False
    return replace(facts, policy=policy)


def plan_manual_strand_escalation(
    project: str,
    verdict: StrandedWorkVerdict,
) -> _ManualStrandEscalatePlan:
    """Return disable reasons and, when allowed, the launch decision."""
    config = get_escalation_config()
    strand_floor = config.floors.strand
    last_turn = verdict.last_turn.strip() if isinstance(verdict.last_turn, str) else ""
    already_rung: str | None = None
    if verdict.last_turn_artifact_dir:
        lineage = read_escalation_lineage(verdict.last_turn_artifact_dir)
        if lineage is not None and lineage.trigger == "strand":
            already_rung = lineage.to_rung

    if already_rung:
        return _ManualStrandEscalatePlan(
            disabled_reason=already_escalated_reason(already_rung),
            already_escalated_rung=already_rung,
            strand_floor=strand_floor,
        )
    if not last_turn:
        return _ManualStrandEscalatePlan(
            disabled_reason=NO_LAST_TURN_REASON,
            already_escalated_rung=None,
            strand_floor=strand_floor,
        )
    if not strand_floor:
        return _ManualStrandEscalatePlan(
            disabled_reason=NO_FLOOR_TARGET_REASON,
            already_escalated_rung=None,
            strand_floor=None,
        )

    episode_key = episode_key_for(
        trigger="strand",
        project=project,
        bead_id=verdict.bead_id,
        stranded_since=verdict.since,
    )
    existing = incident_for_episode(episode_key)
    if existing is not None:
        rung = existing.get("to_rung")
        note_rung = rung.strip() if isinstance(rung, str) and rung.strip() else None
        reason = (
            already_escalated_reason(note_rung)
            if note_rung
            else ALREADY_HAS_INCIDENT_REASON
        )
        return _ManualStrandEscalatePlan(
            disabled_reason=reason,
            already_escalated_rung=note_rung,
            strand_floor=strand_floor,
            episode_key=episode_key,
        )

    artifact_dir = verdict.last_turn_artifact_dir
    if not artifact_dir:
        return _ManualStrandEscalatePlan(
            disabled_reason=NO_FLOOR_TARGET_REASON,
            already_escalated_rung=None,
            strand_floor=strand_floor,
            episode_key=episode_key,
        )

    facts = gather_escalation_facts(artifact_dir)
    ladder = [
        item for item in facts.policy.get("ladder") or [] if isinstance(item, str)
    ]
    rank_request: CapabilityRankRequest = {
        "schema_version": capability_rung_wire_schema_version(),
        "ladder": ladder,
        "model_facts": dict(facts.model_facts),
        "alias_candidates": {
            rung: list(candidates)
            for rung, candidates in facts.alias_candidates.items()
        },
        "top_models": list(facts.policy.get("top_models") or []),
    }
    rank = capability_rank(rank_request)
    current_index = _rung_index(ladder, rank.get("rung"))
    floor_index = _rung_index(ladder, strand_floor)
    if (
        current_index is not None
        and floor_index is not None
        and current_index >= floor_index
    ):
        return _ManualStrandEscalatePlan(
            disabled_reason=AT_OR_ABOVE_FLOOR_REASON,
            already_escalated_rung=None,
            strand_floor=strand_floor,
            facts=facts,
            episode_key=episode_key,
        )

    decision = escalation_decision(_target_facts(facts).decision_request("strand"))
    concrete = decision.get("concrete")
    if decision.get("verdict") != "escalate" or not (
        isinstance(concrete, str) and concrete.strip()
    ):
        return _ManualStrandEscalatePlan(
            disabled_reason=NO_FLOOR_TARGET_REASON,
            already_escalated_rung=None,
            strand_floor=strand_floor,
            decision=decision,
            facts=facts,
            episode_key=episode_key,
        )
    return _ManualStrandEscalatePlan(
        disabled_reason=None,
        already_escalated_rung=None,
        strand_floor=strand_floor,
        decision=decision,
        facts=facts,
        episode_key=episode_key,
    )


def execute_manual_strand_escalation(
    project: str,
    verdict: StrandedWorkVerdict,
) -> Any:
    """Reserve a ledger incident and launch the at-floor successor."""
    plan = plan_manual_strand_escalation(project, verdict)
    if plan.disabled_reason:
        raise ManualStrandEscalateDisabled(plan.disabled_reason)
    if plan.decision is None or plan.episode_key is None:
        raise ManualStrandEscalateDisabled(NO_FLOOR_TARGET_REASON)
    last_turn = verdict.last_turn.strip() if isinstance(verdict.last_turn, str) else ""
    try:
        incident = reserve_strand_escalation_incident(
            project,
            bead_id=verdict.bead_id,
            stranded_since=verdict.since,
            last_turn=last_turn or "unknown",
            last_turn_artifact_dir=verdict.last_turn_artifact_dir,
            cause=verdict.reason or "kept",
            episode_key=plan.episode_key,
            decision=plan.decision,
            predecessor=last_turn or "unknown",
            stranded_assignee=verdict.owner,
            session=verdict.session,
            deliberate=True,
        )
    except EpisodeAlreadyReserved as exc:
        rung = exc.incident.get("to_rung")
        reason = (
            already_escalated_reason(rung)
            if isinstance(rung, str) and rung.strip()
            else ALREADY_HAS_INCIDENT_REASON
        )
        raise ManualStrandEscalateDisabled(reason) from None
    try:
        return submit_reserved_strand_escalation(incident)
    except Exception as exc:
        incident_id = str(incident.get("incident_id") or "").strip()
        if incident_id:
            fail_incident(incident_id, f"launch submission failed: {exc}")
        raise


__all__ = [
    "ALREADY_HAS_INCIDENT_REASON",
    "AT_OR_ABOVE_FLOOR_REASON",
    "ManualStrandEscalateDisabled",
    "NO_FLOOR_TARGET_REASON",
    "NO_LAST_TURN_REASON",
    "execute_manual_strand_escalation",
    "plan_manual_strand_escalation",
]
