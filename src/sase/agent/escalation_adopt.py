"""Adoption helpers for escalation-pipe lineage, launch, and fail-open."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
import json
import time
from typing import Any

from sase.agent.escalation_ledger import fail_incident, incident_by_id, launch_incident
from sase.agent.escalation_lineage import EscalationLineage, write_escalation_lineage
from sase.agent.escalation_publish import (
    PublishedBoundary,
    publish_withheld_boundary,
    read_escalation_fallback,
)
from sase.agent.staged_handoff import StagedHandoffError
from sase.axe._run_agent_exec_staged_shared import (
    ESCALATION_FALLBACK_REFS,
    StagedAdoptionOutcome,
)

PLAN_ESCALATION_TRIGGERS = frozenset({"tale_plan", "epic_plan", "legend_plan"})


def _optional_text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _lineage_from_escalation_payload(
    payload: Mapping[str, Any],
) -> EscalationLineage | None:
    """Parse successor lineage from a staged pipe's ``escalation`` payload."""
    escalation = payload.get("escalation")
    if not isinstance(escalation, Mapping):
        return None
    incident_id = _optional_text(escalation.get("incident_id"))
    trigger = _optional_text(escalation.get("trigger"))
    from_rung = _optional_text(escalation.get("from_rung")) or "unknown"
    to_rung = _optional_text(escalation.get("to_rung"))
    predecessor = _optional_text(escalation.get("predecessor")) or "unknown"
    if incident_id is None or trigger is None or to_rung is None:
        return None
    return EscalationLineage(
        incident_id=incident_id,
        trigger=trigger,
        from_rung=from_rung,
        to_rung=to_rung,
        predecessor=predecessor,
    )


def _questions_from_escalation_payload(
    payload: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Return the withheld questions from a pipe escalation payload."""
    escalation = payload.get("escalation")
    if not isinstance(escalation, Mapping):
        return []
    nested = escalation.get("payload")
    if not isinstance(nested, Mapping):
        return []
    questions = nested.get("questions")
    if isinstance(questions, list):
        return [item for item in questions if isinstance(item, dict)]
    raw = nested.get("questions_json")
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return []
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
    return []


def persist_pipe_escalation_launch(
    payload: Mapping[str, Any],
    *,
    successor_dir: str,
    successor_name: str,
    launch_identity: str,
    staged_id: str,
) -> None:
    """Write successor lineage and move the reserved incident to launched."""
    lineage = _lineage_from_escalation_payload(payload)
    if lineage is None:
        return
    write_escalation_lineage(successor_dir, lineage)
    launch_incident(
        incident_id=lineage.incident_id,
        staged_identity=staged_id,
        launch_identity=launch_identity,
        successor=successor_name,
    )


def escalation_withdrawn(
    payload: Mapping[str, Any], *, origin: str, staged_id: str
) -> bool:
    """Return whether this stage's escalation must never launch a successor.

    True once its fallback began or its incident failed or was stopped: the
    human owns the withheld boundary, and a successor would compete with it.
    """
    lineage = _lineage_from_escalation_payload(payload)
    if lineage is None:
        return False
    if read_escalation_fallback(origin, staged_id) is not None:
        return True
    incident = incident_by_id(lineage.incident_id)
    return bool(incident and incident.get("state") in {"failed", "cancelled"})


def escalation_has_plan_draft(payload: Mapping[str, Any]) -> bool:
    """Return True when the staged pipe carries a withheld plan draft."""
    return _plan_draft_from_escalation_payload(payload) is not None


def escalation_has_questions(payload: Mapping[str, Any]) -> bool:
    """Return True when the staged pipe carries withheld questions."""
    return bool(_questions_from_escalation_payload(payload))


def escalation_trigger(payload: Mapping[str, Any]) -> str | None:
    """Return the escalation trigger carried by a staged pipe payload, if any."""
    escalation = payload.get("escalation")
    if not isinstance(escalation, Mapping):
        return None
    trigger = escalation.get("trigger")
    return trigger if isinstance(trigger, str) and trigger else None


def _fail_escalation_pipe(
    payload: Mapping[str, Any],
    reason: str,
) -> list[dict[str, Any]] | None:
    """Mark the pipe's incident failed and return the withheld questions."""
    lineage = _lineage_from_escalation_payload(payload)
    questions = _questions_from_escalation_payload(payload)
    if lineage is None or not questions:
        return None
    try:
        fail_incident(lineage.incident_id, reason)
    except Exception:  # noqa: BLE001 - still return the withheld questions.
        pass
    return questions


def _questions_payload_for_fallback(
    payload: Mapping[str, Any],
    reason: str,
) -> dict[str, Any] | None:
    """Build a questions adopter payload after an escalation-pipe failure."""
    questions = _fail_escalation_pipe(payload, reason)
    if questions is None:
        return None
    extra = payload.get("escalation")
    asker_rank = None
    if isinstance(extra, Mapping):
        nested = extra.get("payload")
        if isinstance(nested, Mapping) and isinstance(nested.get("asker_rank"), dict):
            asker_rank = nested.get("asker_rank")
    result: dict[str, Any] = {
        "questions": questions,
        "escalation_unavailable": f"escalation failed: {reason}",
    }
    if isinstance(asker_rank, dict):
        result["asker_rank"] = asker_rank
    return result


def _plan_draft_from_escalation_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Return the carried plan draft from a pipe escalation payload."""
    escalation = payload.get("escalation")
    if not isinstance(escalation, Mapping):
        return None
    nested = escalation.get("payload")
    if not isinstance(nested, Mapping):
        return None
    draft = nested.get("plan_draft")
    if not isinstance(draft, Mapping):
        return None
    draft_path = draft.get("draft_path")
    tier = draft.get("tier")
    if (
        not isinstance(draft_path, str)
        or not draft_path
        or tier not in ("tale", "epic", "legend")
    ):
        return None
    association = draft.get("bead_association")
    result: dict[str, Any] = {
        "draft_path": draft_path,
        "tier": tier,
        "bead_association": dict(association)
        if isinstance(association, Mapping)
        else {},
        "escalation": escalation,
    }
    asker_rank = nested.get("asker_rank")
    if isinstance(asker_rank, dict):
        result["asker_rank"] = asker_rank
    return result


def _incident_from_staged_payload(
    payload: Mapping[str, Any],
    *,
    origin: str,
    staged_id: str,
) -> dict[str, Any]:
    """Build a publisher incident from a staged pipe payload."""
    lineage = _lineage_from_escalation_payload(payload)
    nested: dict[str, Any] = {"predecessor_artifacts_dir": origin}
    escalation = payload.get("escalation")
    if isinstance(escalation, Mapping):
        raw = escalation.get("payload")
        if isinstance(raw, Mapping):
            nested.update(dict(raw))
    incident: dict[str, Any] = {
        "incident_id": lineage.incident_id if lineage is not None else "",
        "trigger": lineage.trigger if lineage is not None else "question",
        "predecessor": lineage.predecessor if lineage is not None else None,
        "payload": nested,
        "state": "failed",
        "staged_identity": staged_id,
    }
    if lineage is None:
        return incident
    stored = incident_by_id(lineage.incident_id)
    if stored is None:
        return incident
    stored_payload = stored.get("payload")
    if isinstance(stored_payload, Mapping):
        merged = dict(stored_payload)
        merged.update(nested)
        incident["payload"] = merged
    for key in ("state", "reason", "episode_key", "to_rung", "staged_identity"):
        value = stored.get(key)
        if value:
            incident[key] = value
    if staged_id:
        incident["staged_identity"] = staged_id
    return incident


def _publish_staged_fallback(
    staged_record: Mapping[str, Any],
    ctx: Any,
    continuation: Any,
    response: str,
    *,
    reason: str,
) -> StagedAdoptionOutcome:
    payload = staged_record.get("payload")
    if not isinstance(payload, Mapping):
        raise StagedHandoffError("staged pipe payload is malformed")
    staged_id = str(staged_record.get("staged_id") or "")
    origin = continuation.state.current_artifacts_dir
    incident = _incident_from_staged_payload(
        payload, origin=origin, staged_id=staged_id
    )
    if not incident.get("incident_id"):
        raise StagedHandoffError(f"escalation failed: {reason}")
    result = publish_withheld_boundary(
        incident,
        headline=(
            "escalation stopped"
            if incident.get("state") == "cancelled"
            else f"escalation failed: {reason}"
        ),
        now=time.time(),
        ctx=ctx,
        state=continuation.state,
        response=response,
        staged_id=staged_id,
        origin_artifacts_dir=origin,
    )
    if not isinstance(result, PublishedBoundary):
        raise StagedHandoffError(f"escalation failed: {reason}")
    gate = result.gate_artifacts_dir
    refs: dict[str, Any] = {**ESCALATION_FALLBACK_REFS, "escalation_failed": reason}
    if isinstance(gate, str) and gate.strip():
        refs["gate_artifacts_dir"] = gate
    return StagedAdoptionOutcome(
        outcome=result.outcome,
        custodian=gate or origin,
        refs=refs,
    )


def adopt_escalation_plan_fallback(
    staged_record: Mapping[str, Any],
    ctx: Any,
    continuation: Any,
    response: str,
    *,
    reason: str,
) -> StagedAdoptionOutcome:
    """Adopt the original plan after an escalation pipe fails.

    The draft was never archived at stage time, so the archive step runs
    here, in the adopter, before publishing through the normal plan path.
    """
    payload = staged_record.get("payload")
    if not isinstance(payload, Mapping):
        raise StagedHandoffError("staged pipe payload is malformed")
    draft = _plan_draft_from_escalation_payload(payload)
    if draft is None:
        raise StagedHandoffError(f"escalation failed: {reason}")
    lineage = _lineage_from_escalation_payload(payload)
    if lineage is not None:
        try:
            fail_incident(lineage.incident_id, reason)
        except Exception:  # noqa: BLE001 - still publish the original plan.
            pass
    return _publish_staged_fallback(
        staged_record,
        ctx,
        continuation,
        response,
        reason=reason,
    )


def adopt_escalation_questions_fallback(
    staged_record: Mapping[str, Any],
    ctx: Any,
    continuation: Any,
    response: str,
    *,
    reason: str,
) -> StagedAdoptionOutcome:
    """Adopt the original questions after an escalation pipe fails."""
    payload = staged_record.get("payload")
    if not isinstance(payload, Mapping):
        raise StagedHandoffError("staged pipe payload is malformed")
    questions_payload = _questions_payload_for_fallback(payload, reason)
    if questions_payload is None:
        raise StagedHandoffError(f"escalation failed: {reason}")
    return _publish_staged_fallback(
        staged_record,
        ctx,
        continuation,
        response,
        reason=reason,
    )


def adopt_escalation_empty_fallback(
    staged_record: Mapping[str, Any],
    ctx: Any,
    continuation: Any,
    response: str,
    *,
    reason: str,
) -> StagedAdoptionOutcome:
    """Fail an empty-payload escalation and publish an inbox notification.

    No gate takes the work over, so the turn ends ``failed``, exactly like an
    ordinary pipe whose launch failed.
    """
    payload = staged_record.get("payload")
    if not isinstance(payload, Mapping):
        raise StagedHandoffError("staged pipe payload is malformed")
    lineage = _lineage_from_escalation_payload(payload)
    if lineage is None:
        raise StagedHandoffError(f"escalation failed: {reason}")
    try:
        fail_incident(lineage.incident_id, reason)
    except Exception:  # noqa: BLE001 - still publish the notification.
        pass
    adopted = _publish_staged_fallback(
        staged_record,
        ctx,
        continuation,
        response,
        reason=reason,
    )
    return replace(adopted, outcome="failed")


__all__ = [
    "PLAN_ESCALATION_TRIGGERS",
    "adopt_escalation_empty_fallback",
    "adopt_escalation_plan_fallback",
    "adopt_escalation_questions_fallback",
    "escalation_has_plan_draft",
    "escalation_has_questions",
    "escalation_trigger",
    "escalation_withdrawn",
    "persist_pipe_escalation_launch",
    "read_escalation_fallback",
]
