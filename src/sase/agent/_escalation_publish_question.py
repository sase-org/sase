"""Question-gate publishing for withheld escalation boundaries."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sase.agent._escalation_publish_fallback import maybe_write_fallback_intent
from sase.agent._escalation_publish_incident import asker_rank, questions_from_incident
from sase.agent._escalation_publish_runner import impersonate_creator, runner_for_origin
from sase.agent._escalation_publish_types import PublishedBoundary
from sase.agent.escalation_ledger import (
    claim_boundary_publishing,
    mark_boundary_published,
    update_publishing_claim,
)


def publish_question_gate(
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
    """Publish the withheld question gate for *incident* exactly once."""
    questions = questions_from_incident(incident)
    if not questions:
        raise RuntimeError("withheld boundary is missing from the incident")
    claim = existing_claim or claim_boundary_publishing(incident_id, kind="question")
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
        kind="questions",
        questions=questions,
    )
    runner = runner_for_origin(origin, ctx=ctx, state=state)
    q_data: dict[str, Any] = {
        "questions": questions,
        "escalation_unavailable": headline,
    }
    rank = asker_rank(incident)
    if rank is not None:
        q_data["asker_rank"] = rank
    from sase.axe.run_agent_exec_questions import handle_staged_questions_marker

    with impersonate_creator(origin, runner.creator_name):
        outcome = handle_staged_questions_marker(
            q_data,
            runner.ctx,
            runner.state,
            provider_response=response or "",
            staged_id=staged_id,
            approval_context=approval_context,
            session_id=stored_gate,
            republish=runner.republish,
        )
    gate_dir = getattr(runner.state, "question_gate_artifacts_dir", None)
    gate_dir = gate_dir if isinstance(gate_dir, str) and gate_dir.strip() else None
    update_publishing_claim(
        incident_id,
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
        kind="questions",
        questions=questions,
        gate_artifacts_dir=gate_dir,
    )
    return PublishedBoundary(
        kind="question",
        gate_id=stored_gate,
        gate_artifacts_dir=gate_dir,
        outcome=outcome if isinstance(outcome, str) else None,
        created=True,
    )


__all__ = [
    "publish_question_gate",
]
