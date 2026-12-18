"""Exactly-once withheld-boundary publish orchestrator."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.agent._escalation_publish_existing import adopt_existing_gate
from sase.agent._escalation_publish_incident import (
    plan_draft_from_incident,
    questions_from_incident,
)
from sase.agent._escalation_publish_notification import publish_notification
from sase.agent._escalation_publish_plan import publish_plan_gate
from sase.agent._escalation_publish_question import publish_question_gate
from sase.agent._escalation_publish_retry import (
    MAX_BOUNDARY_GATE_RETRIES,
    is_failed_unpublished_gate_turn,
    is_failed_unpublished_member,
    publish_inbox_fallback,
    retry_gate_id,
)
from sase.agent._escalation_publish_types import PublishedBoundary
from sase.agent.escalation_ledger import (
    boundary_gate_id,
    boundary_was_published,
    mark_boundary_published,
    publishing_claim_for,
    update_publishing_claim,
)

_PLAN_TRIGGERS = frozenset({"tale_plan", "epic_plan", "legend_plan"})
_QUESTION_TRIGGERS = frozenset({"question"})


def publish_withheld_boundary(
    incident: Mapping[str, Any],
    *,
    headline: str,
    now: float,
    ctx: Any | None = None,
    state: Any | None = None,
    response: str | None = None,
    staged_id: str | None = None,
    approval_context: Mapping[str, Any] | None = None,
    origin_artifacts_dir: str | None = None,
) -> PublishedBoundary | None:
    """Publish the withheld question or plan gate exactly once.

    Returns ``None`` when a question or plan gate cannot be created yet
    (missing origin artifacts). Callers should retry without treating the
    boundary as published.
    """
    incident_id = str(incident.get("incident_id") or "").strip()
    if not incident_id:
        return None
    gate_id = boundary_gate_id(incident_id)
    kind = _boundary_kind(incident)
    existing_claim = publishing_claim_for(incident_id)
    if boundary_was_published(incident_id):
        return _already_published(existing_claim, kind=kind, gate_id=gate_id)
    if existing_claim is not None:
        stored_dir = existing_claim.get("gate_artifacts_dir")
        if isinstance(stored_dir, str) and stored_dir.strip():
            mark_boundary_published(incident_id)
            return _already_published(existing_claim, kind=kind, gate_id=gate_id)

    if kind == "notification":
        return publish_notification(
            incident,
            incident_id=incident_id,
            gate_id=gate_id,
            headline=headline,
            now=now,
        )
    origin = _resolve_origin_artifacts_dir(
        incident,
        origin_artifacts_dir=origin_artifacts_dir,
        ctx=ctx,
        state=state,
    )
    if origin is None:
        return None
    if existing_claim is not None:
        gate_dir = adopt_existing_gate(
            gate_id, origin=origin, claim=existing_claim, ctx=ctx, state=state
        )
        if gate_dir is not None:
            claim = update_publishing_claim(incident_id, gate_artifacts_dir=gate_dir)
            mark_boundary_published(incident_id)
            return _already_published(claim, kind=kind, gate_id=gate_id)
        adopted = _adopt_retry_attempt_gate(
            existing_claim, origin=origin, ctx=ctx, state=state
        )
        if adopted is not None:
            attempt_id, gate_dir = adopted
            claim = update_publishing_claim(
                incident_id, gate_artifacts_dir=gate_dir
            ) or dict(existing_claim)
            mark_boundary_published(incident_id)
            return _already_published_attempt(
                claim, kind=kind, gate_id=attempt_id, gate_dir=gate_dir
            )
    if kind == "plan":

        def _publish(
            claim: Mapping[str, Any] | None,
        ) -> PublishedBoundary | None:
            return publish_plan_gate(
                incident,
                incident_id=incident_id,
                gate_id=gate_id,
                headline=headline,
                origin=origin,
                ctx=ctx,
                state=state,
                response=response,
                staged_id=staged_id,
                approval_context=approval_context,
                existing_claim=claim,
            )

    else:

        def _publish(
            claim: Mapping[str, Any] | None,
        ) -> PublishedBoundary | None:
            return publish_question_gate(
                incident,
                incident_id=incident_id,
                gate_id=gate_id,
                headline=headline,
                origin=origin,
                ctx=ctx,
                state=state,
                response=response,
                staged_id=staged_id,
                approval_context=approval_context,
                existing_claim=claim,
            )

    try:
        return _publish(existing_claim)
    except BaseException as exc:
        if not is_failed_unpublished_gate_turn(exc):
            raise
    return _claim_retry_and_republish(
        incident,
        _publish,
        incident_id=incident_id,
        gate_id=gate_id,
        headline=headline,
        origin=origin,
        now=now,
        kind=kind,
    )


def _adopt_retry_attempt_gate(
    claim: Mapping[str, Any],
    *,
    origin: str,
    ctx: Any | None,
    state: Any | None,
) -> tuple[str, str] | None:
    """Adopt a published retry-attempt gate claimed by an earlier pass."""
    attempt_id = claim.get("attempt_gate_id")
    if not isinstance(attempt_id, str) or not attempt_id.strip():
        return None
    gate_dir = adopt_existing_gate(
        attempt_id.strip(), origin=origin, claim=claim, ctx=ctx, state=state
    )
    if gate_dir is None:
        return None
    return attempt_id.strip(), gate_dir


def _already_published_attempt(
    claim: Mapping[str, Any] | None,
    *,
    kind: str,
    gate_id: str,
    gate_dir: str,
) -> PublishedBoundary:
    """Describe a retry-attempt gate an earlier pass already made visible."""

    def _stored(key: str) -> str | None:
        value = claim.get(key) if isinstance(claim, Mapping) else None
        return value.strip() if isinstance(value, str) and value.strip() else None

    stored_kind = _stored("kind") or kind
    return PublishedBoundary(
        kind=stored_kind,
        gate_id=gate_id,
        gate_artifacts_dir=gate_dir,
        archived_plan_path=_stored("archived_plan_path"),
        outcome=None if stored_kind == "notification" else "gated",
        created=False,
    )


def _claim_retry_and_republish(
    incident: Mapping[str, Any],
    publish: Any,
    *,
    incident_id: str,
    gate_id: str,
    headline: str,
    origin: str,
    now: float,
    kind: str,
) -> PublishedBoundary | None:
    """Claim the next bounded retry attempt and republish under its id.

    The incident gate id names a failed-unpublished member the
    transaction refuses to reuse. The next attempt id is claimed on the
    incident's publishing claim, so a crash between the claim and a
    visible gate reuses the same id instead of claiming another row.
    When retries are exhausted, the withheld decision goes to the human
    inbox instead.
    """
    from sase.gate_turn.store import find_gate_turn_by_gate_id
    from sase.turns.settlement import project_name_from_artifacts_dir

    claim = publishing_claim_for(incident_id) or {}
    raw_attempt = claim.get("attempt_index")
    attempt = (
        raw_attempt
        if isinstance(raw_attempt, int)
        and not isinstance(raw_attempt, bool)
        and raw_attempt > 0
        else 0
    )
    active = claim.get("attempt_gate_id")
    if isinstance(active, str) and active.strip():
        member = find_gate_turn_by_gate_id(
            project_name_from_artifacts_dir(origin), active.strip()
        )
        if member is not None and not is_failed_unpublished_member(member):
            return publish(publishing_claim_for(incident_id))
    attempt += 1
    if attempt > MAX_BOUNDARY_GATE_RETRIES:
        return publish_inbox_fallback(
            incident,
            incident_id=incident_id,
            gate_id=gate_id,
            headline=headline,
            now=now,
            kind=kind,
            attempts=1 + MAX_BOUNDARY_GATE_RETRIES,
        )
    update_publishing_claim(
        incident_id,
        attempt_index=attempt,
        attempt_gate_id=retry_gate_id(incident_id, attempt),
    )
    return publish(publishing_claim_for(incident_id))


def _already_published(
    claim: Mapping[str, Any] | None,
    *,
    kind: str,
    gate_id: str,
) -> PublishedBoundary:
    """Describe a boundary some earlier pass already made visible.

    A question or plan gate owns the origin's work from then on, so a live
    runner that replays it must stop as ``gated`` rather than continue.
    """

    def _stored(key: str) -> str | None:
        value = claim.get(key) if isinstance(claim, Mapping) else None
        return value.strip() if isinstance(value, str) and value.strip() else None

    stored_kind = _stored("kind") or kind
    return PublishedBoundary(
        kind=stored_kind,
        gate_id=_stored("gate_id") or gate_id,
        gate_artifacts_dir=_stored("gate_artifacts_dir"),
        archived_plan_path=_stored("archived_plan_path"),
        outcome=None if stored_kind == "notification" else "gated",
        created=False,
    )


def _boundary_kind(incident: Mapping[str, Any]) -> str:
    trigger = str(incident.get("trigger") or "").strip()
    if trigger == "strand":
        return "notification"
    questions = questions_from_incident(incident)
    draft = plan_draft_from_incident(incident)
    if trigger in _PLAN_TRIGGERS or (trigger == "voluntary" and draft is not None):
        return "plan"
    if trigger in _QUESTION_TRIGGERS or (trigger == "voluntary" and questions):
        return "question"
    if trigger == "voluntary" and not questions and draft is None:
        return "notification"
    if questions:
        return "question"
    if draft is not None:
        return "plan"
    if trigger in _QUESTION_TRIGGERS:
        return "question"
    if trigger in _PLAN_TRIGGERS:
        return "plan"
    return "notification"


def _resolve_origin_artifacts_dir(
    incident: Mapping[str, Any],
    *,
    origin_artifacts_dir: str | None,
    ctx: Any | None,
    state: Any | None,
) -> str | None:
    candidates: list[object] = []
    if origin_artifacts_dir:
        candidates.append(origin_artifacts_dir)
    if state is not None:
        candidates.append(getattr(state, "current_artifacts_dir", None))
    if ctx is not None:
        candidates.append(getattr(ctx, "artifacts_dir", None))
    payload = incident.get("payload")
    if isinstance(payload, Mapping):
        candidates.append(payload.get("predecessor_artifacts_dir"))
        candidates.append(payload.get("last_turn_artifact_dir"))
    for candidate in candidates:
        if (
            isinstance(candidate, str)
            and candidate.strip()
            and Path(candidate).is_dir()
        ):
            return candidate.strip()
    predecessor = incident.get("predecessor")
    if isinstance(predecessor, str) and predecessor.strip():
        try:
            from sase.agent.names import find_named_agent

            found = find_named_agent(predecessor.strip(), include_dead=True)
        except Exception:  # noqa: BLE001 - lookup is best-effort for origin.
            found = None
        path = getattr(found, "artifacts_dir", None) if found is not None else None
        if isinstance(path, str) and path.strip() and Path(path).is_dir():
            return path.strip()
    return None


__all__ = [
    "publish_withheld_boundary",
]
