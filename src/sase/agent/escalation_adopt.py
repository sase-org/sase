"""Adoption helpers for escalation-pipe lineage, launch, and fail-open."""

from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path
from typing import Any

from sase.agent.escalation_ledger import fail_incident, incident_by_id, launch_incident
from sase.agent.escalation_lineage import EscalationLineage, write_escalation_lineage
from sase.agent.staged_handoff import StagedHandoffError
from sase.axe._run_agent_exec_staged_shared import StagedAdoptionOutcome

PLAN_ESCALATION_TRIGGERS = frozenset({"tale_plan", "epic_plan"})

_FALLBACK_FILENAME = "escalation_fallback.json"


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


def escalation_incident_failed(payload: Mapping[str, Any]) -> bool:
    """Return True when the pipe's escalation incident is already failed."""
    lineage = _lineage_from_escalation_payload(payload)
    if lineage is None:
        return False
    incident = incident_by_id(lineage.incident_id)
    return bool(incident and incident.get("state") == "failed")


def read_escalation_fallback(
    artifacts_dir: str, staged_id: str
) -> dict[str, Any] | None:
    """Return a previously persisted fallback marker for *staged_id*."""
    path = Path(artifacts_dir) / _FALLBACK_FILENAME
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeError):
        return None
    if not isinstance(raw, dict):
        return None
    if str(raw.get("staged_id") or "") != staged_id:
        return None
    return raw


def escalation_trigger(payload: Mapping[str, Any]) -> str | None:
    """Return the escalation trigger carried by a staged pipe payload, if any."""
    escalation = payload.get("escalation")
    if not isinstance(escalation, Mapping):
        return None
    trigger = escalation.get("trigger")
    return trigger if isinstance(trigger, str) and trigger else None


def _write_escalation_fallback(
    artifacts_dir: str,
    *,
    staged_id: str,
    reason: str,
    questions: list[dict[str, Any]] | None = None,
    kind: str = "questions",
    plan_file: str | None = None,
    gate_artifacts_dir: str | None = None,
) -> None:
    """Record that an escalation pipe fell back to the original boundary."""
    payload: dict[str, Any] = {
        "staged_id": staged_id,
        "reason": reason,
        "kind": kind,
        "gate_artifacts_dir": gate_artifacts_dir,
    }
    if questions is not None:
        payload["questions"] = questions
    if plan_file is not None:
        payload["plan_file"] = plan_file
    path = Path(artifacts_dir) / _FALLBACK_FILENAME
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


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
        or tier not in ("tale", "epic")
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


def _archive_fallback_plan_draft(
    *,
    origin: str,
    draft_path: str,
    tier: str,
    bead_association: Mapping[str, Any],
    reason: str,
) -> Path:
    """Archive the carried draft at fallback time and return the archived path.

    The archive step runs in the adopter — not at stage time — because the
    escalated draft was never formatted, stamped, or moved when it converted
    to a pipe.
    """
    from sase.main.plan_propose_handler import (
        PlanArchiveError,
        archive_fallback_plan_draft,
    )

    association = {
        key: value
        for key, value in dict(bead_association).items()
        if isinstance(value, str)
    }
    try:
        return archive_fallback_plan_draft(
            origin=origin,
            draft_path=draft_path,
            tier=tier,
            bead_association=association,
        )
    except PlanArchiveError as exc:
        raise StagedHandoffError(
            f"escalation failed: {reason}; fallback archive failed: {exc}"
        ) from exc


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
    staged_id = str(staged_record.get("staged_id") or "")
    origin = continuation.state.current_artifacts_dir
    existing = read_escalation_fallback(origin, staged_id)
    if existing is not None:
        gate = existing.get("gate_artifacts_dir")
        return StagedAdoptionOutcome(
            outcome=None,
            custodian=gate if isinstance(gate, str) and gate else origin,
            refs={"escalation_fallback": True, "escalation_failed": reason},
        )
    draft = _plan_draft_from_escalation_payload(payload)
    if draft is None:
        raise StagedHandoffError(f"escalation failed: {reason}")
    lineage = _lineage_from_escalation_payload(payload)
    if lineage is not None:
        try:
            fail_incident(lineage.incident_id, reason)
        except Exception:  # noqa: BLE001 - still publish the original plan.
            pass
    archived = _archive_fallback_plan_draft(
        origin=origin,
        draft_path=str(draft["draft_path"]),
        tier=str(draft["tier"]),
        bead_association=draft["bead_association"]
        if isinstance(draft.get("bead_association"), Mapping)
        else {},
        reason=reason,
    )
    from sase.axe.run_agent_exec_plan import handle_staged_plan_marker

    plan_payload: dict[str, Any] = {
        "plan_file": str(archived),
        "original_file": str(draft["draft_path"]),
        "escalation_unavailable": f"escalation failed: {reason}",
    }
    if isinstance(draft.get("asker_rank"), dict):
        plan_payload["asker_rank"] = draft["asker_rank"]
    outcome = handle_staged_plan_marker(
        plan_payload,
        ctx,
        continuation.state,
        planner_response=response,
        staged_id=staged_id,
    )
    gate = continuation.state.plan_gate_artifacts_dir
    _write_escalation_fallback(
        origin,
        staged_id=staged_id,
        reason=reason,
        kind="plan",
        plan_file=str(archived),
        gate_artifacts_dir=gate if isinstance(gate, str) else None,
    )
    refs: dict[str, Any] = {
        "escalation_fallback": True,
        "escalation_failed": reason,
    }
    if isinstance(gate, str) and gate.strip():
        refs["successor_artifacts_dir"] = gate
    return StagedAdoptionOutcome(outcome=outcome, custodian=gate or origin, refs=refs)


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
    staged_id = str(staged_record.get("staged_id") or "")
    origin = continuation.state.current_artifacts_dir
    existing = read_escalation_fallback(origin, staged_id)
    if existing is not None:
        gate = existing.get("gate_artifacts_dir")
        return StagedAdoptionOutcome(
            outcome=None,
            custodian=gate if isinstance(gate, str) and gate else origin,
            refs={"escalation_fallback": True, "escalation_failed": reason},
        )
    questions_payload = _questions_payload_for_fallback(payload, reason)
    if questions_payload is None:
        raise StagedHandoffError(f"escalation failed: {reason}")
    from sase.axe.run_agent_exec_questions import handle_staged_questions_marker

    outcome = handle_staged_questions_marker(
        questions_payload,
        ctx,
        continuation.state,
        provider_response=response,
        staged_id=staged_id,
    )
    gate = continuation.state.question_gate_artifacts_dir
    _write_escalation_fallback(
        origin,
        staged_id=staged_id,
        questions=list(questions_payload.get("questions") or []),
        reason=reason,
        gate_artifacts_dir=gate if isinstance(gate, str) else None,
    )
    refs: dict[str, Any] = {
        "escalation_fallback": True,
        "escalation_failed": reason,
    }
    if isinstance(gate, str) and gate.strip():
        refs["successor_artifacts_dir"] = gate
    return StagedAdoptionOutcome(outcome=outcome, custodian=gate or origin, refs=refs)


__all__ = [
    "PLAN_ESCALATION_TRIGGERS",
    "adopt_escalation_plan_fallback",
    "adopt_escalation_questions_fallback",
    "escalation_incident_failed",
    "escalation_trigger",
    "persist_pipe_escalation_launch",
    "read_escalation_fallback",
]
