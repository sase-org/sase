"""Plan-gate publishing for withheld escalation boundaries."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.agent._escalation_publish_fallback import (
    maybe_write_fallback_intent,
    read_escalation_fallback,
)
from sase.agent._escalation_publish_incident import asker_rank, plan_draft_from_incident
from sase.agent._escalation_publish_runner import impersonate_creator, runner_for_origin
from sase.agent._escalation_publish_types import PublishedBoundary
from sase.agent.escalation_ledger import (
    claim_boundary_publishing,
    mark_boundary_published,
    update_publishing_claim,
)
from sase.agent.staged_handoff import StagedHandoffError


def publish_plan_gate(
    incident: Mapping[str, Any],
    *,
    incident_id: str,
    gate_id: str,
    headline: str,
    origin: str,
    ctx: Any | None,
    state: Any | None,
    response: str | None,
    staged_id: str | None,
    approval_context: Mapping[str, Any] | None,
    existing_claim: Mapping[str, Any] | None,
) -> PublishedBoundary | None:
    """Publish the withheld plan gate for *incident* exactly once."""
    draft = plan_draft_from_incident(incident)
    claim = existing_claim or claim_boundary_publishing(incident_id, kind="plan")
    archived = _archived_plan_path(claim) or _fallback_archived_plan_path(
        origin, incident=incident, staged_id=staged_id
    )
    if archived is None:
        if draft is None:
            raise RuntimeError("withheld boundary is missing from the incident")
        archived_path = _archive_fallback_plan_draft(
            origin=origin,
            draft_path=str(draft["draft_path"]),
            tier=str(draft["tier"]),
            bead_association=draft["bead_association"]
            if isinstance(draft.get("bead_association"), Mapping)
            else {},
            reason=headline,
        )
        archived = str(archived_path)
    if archived:
        updated = update_publishing_claim(incident_id, archived_plan_path=archived)
        if updated is not None:
            claim = updated
    stored_gate = gate_id
    if isinstance(claim, Mapping):
        stored = claim.get("gate_id")
        if isinstance(stored, str) and stored.strip():
            stored_gate = stored.strip()
        # A claimed retry attempt owns creation from here on: the original
        # id names a failed-unpublished member the transaction refuses.
        attempt = claim.get("attempt_gate_id")
        if isinstance(attempt, str) and attempt.strip():
            stored_gate = attempt.strip()
    maybe_write_fallback_intent(
        origin,
        incident=incident,
        incident_id=incident_id,
        gate_id=stored_gate,
        headline=headline,
        staged_id=staged_id,
        kind="plan",
        plan_file=archived,
    )
    runner = runner_for_origin(origin, ctx=ctx, state=state)
    plan_data: dict[str, Any] = {
        "plan_file": archived,
        "escalation_unavailable": headline,
    }
    if draft is not None:
        plan_data["original_file"] = str(draft["draft_path"])
        rank = draft.get("asker_rank")
        if isinstance(rank, dict):
            plan_data["asker_rank"] = rank
    else:
        rank = asker_rank(incident)
        if rank is not None:
            plan_data["asker_rank"] = rank
    from sase.axe.run_agent_exec_plan import handle_staged_plan_marker

    with impersonate_creator(origin, runner.creator_name):
        outcome = handle_staged_plan_marker(
            plan_data,
            runner.ctx,
            runner.state,
            planner_response=response or "",
            staged_id=staged_id,
            approval_context=approval_context,
            session_id=stored_gate,
            republish=runner.republish,
        )
    gate_dir = getattr(runner.state, "plan_gate_artifacts_dir", None)
    gate_dir = gate_dir if isinstance(gate_dir, str) and gate_dir.strip() else None
    update_publishing_claim(
        incident_id,
        archived_plan_path=archived,
        gate_artifacts_dir=gate_dir,
    )
    mark_boundary_published(incident_id)
    maybe_write_fallback_intent(
        origin,
        incident=incident,
        incident_id=incident_id,
        gate_id=stored_gate,
        headline=headline,
        staged_id=staged_id,
        kind="plan",
        plan_file=archived,
        gate_artifacts_dir=gate_dir,
    )
    return PublishedBoundary(
        kind="plan",
        gate_id=stored_gate,
        gate_artifacts_dir=gate_dir,
        archived_plan_path=archived,
        outcome=outcome if isinstance(outcome, str) else None,
        created=True,
    )


def _archive_fallback_plan_draft(
    *,
    origin: str,
    draft_path: str,
    tier: str,
    bead_association: Mapping[str, Any],
    reason: str,
) -> Path:
    """Archive the carried draft at fallback time and return the archived path."""
    from sase.main.plan_propose_handler import (
        PlanArchiveError,
        archive_fallback_plan_draft as _archive,
    )

    association = {
        key: value
        for key, value in dict(bead_association).items()
        if isinstance(value, str)
    }
    try:
        return _archive(
            origin=origin,
            draft_path=draft_path,
            tier=tier,
            bead_association=association,
        )
    except PlanArchiveError as exc:
        raise StagedHandoffError(
            f"escalation failed: {reason}; fallback archive failed: {exc}"
        ) from exc


def _archived_plan_path(claim: Mapping[str, Any] | None) -> str | None:
    if not isinstance(claim, Mapping):
        return None
    archived = claim.get("archived_plan_path")
    if isinstance(archived, str) and archived.strip() and Path(archived).is_file():
        return archived.strip()
    return None


def _fallback_archived_plan_path(
    origin: str,
    *,
    incident: Mapping[str, Any],
    staged_id: str | None,
) -> str | None:
    marker_id = staged_id or str(incident.get("staged_identity") or "")
    if not marker_id:
        return None
    marker = read_escalation_fallback(origin, marker_id)
    if marker is None:
        return None
    plan_file = marker.get("plan_file")
    if isinstance(plan_file, str) and plan_file.strip() and Path(plan_file).is_file():
        return plan_file.strip()
    return None


__all__ = [
    "publish_plan_gate",
]
