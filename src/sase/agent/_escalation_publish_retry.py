"""Bounded retry and inbox fallback for withheld-boundary gate creation.

When creating the incident-derived gate raises a transient error, the
gate-turn transaction settles that member as failed-unpublished and every
later pass refuses the same request id. Retrying under the same id is
refused by design, so this module durably claims a bounded series of
distinct attempt ids on the incident's publishing claim and, once those
are exhausted, delivers the withheld decision to the human inbox instead.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from sase.agent._escalation_publish_types import PublishedBoundary
from sase.agent.escalation_ledger import mark_boundary_published

#: Retry gate ids claimed beyond the original incident gate id before the
#: publisher gives up on gates and falls back to the human inbox.
MAX_BOUNDARY_GATE_RETRIES = 2

_FAILED_UNPUBLISHED_MARKER = "failed gate turn that never published"


def retry_gate_id(incident_id: str, attempt: int) -> str:
    """Return the deterministic gate id for retry *attempt* of *incident_id*."""
    return str(
        uuid5(
            NAMESPACE_URL,
            f"sase:escalation:boundary:{incident_id.strip()}:attempt:{attempt}",
        )
    )


def is_failed_unpublished_gate_turn(exc: BaseException) -> bool:
    """Return whether *exc* is the failed-unpublished replay refusal."""
    from sase.gate_turn.models import GateTurnError

    return isinstance(exc, GateTurnError) and _FAILED_UNPUBLISHED_MARKER in str(exc)


def is_failed_unpublished_member(member: Any) -> bool:
    """Return whether a gate-turn member is a failed, never-published row."""
    return (
        getattr(member, "gate_state", None) == "failed"
        and not getattr(member, "bundle_path", None)
        and not getattr(member, "notification_id", None)
    )


def publish_inbox_fallback(
    incident: Mapping[str, Any],
    *,
    incident_id: str,
    gate_id: str,
    headline: str,
    now: float,
    kind: str,
    attempts: int,
) -> PublishedBoundary:
    """Deliver the withheld decision to the human inbox exactly once.

    The gate path is exhausted (every attempt failed to publish), so the
    original decision — the withheld questions or plan draft — is written
    as one deduped inbox notification and the boundary is marked
    published. Later passes are no-ops, so restarts still yield exactly
    one visible decision.
    """
    from sase.agent._escalation_publish_incident import (
        plan_draft_from_incident,
        questions_from_incident,
    )
    from sase.agent.escalation_ledger import publishing_claim_for

    claim = publishing_claim_for(incident_id) or {}
    archived = claim.get("archived_plan_path")
    archived_path = (
        archived.strip() if isinstance(archived, str) and archived.strip() else None
    )
    questions = questions_from_incident(incident)
    draft = plan_draft_from_incident(incident)
    draft_path = draft.get("draft_path") if isinstance(draft, Mapping) else None
    plan_file = archived_path or (
        draft_path.strip()
        if isinstance(draft_path, str) and draft_path.strip()
        else None
    )
    _write_fallback_notification(
        incident,
        incident_id=incident_id,
        gate_id=gate_id,
        headline=headline,
        now=now,
        kind=kind,
        attempts=attempts,
        questions=questions,
        plan_file=plan_file,
    )
    mark_boundary_published(incident_id)
    return PublishedBoundary(
        kind=kind,
        gate_id=gate_id,
        gate_artifacts_dir=None,
        archived_plan_path=archived_path,
        outcome="gated",
        created=True,
    )


def _write_fallback_notification(
    incident: Mapping[str, Any],
    *,
    incident_id: str,
    gate_id: str,
    headline: str,
    now: float,
    kind: str,
    attempts: int,
    questions: list[dict[str, Any]],
    plan_file: str | None,
) -> None:
    """Upsert the one deduped inbox row carrying the withheld decision."""
    from sase.notifications.models import Notification, normalize_notification_tags
    from sase.notifications.store import reconcile_notification_rows

    payload = incident.get("payload")
    payload = payload if isinstance(payload, Mapping) else {}
    notes = [
        f"Escalation boundary for incident {incident_id}",
        headline,
        f"Gate creation failed {attempts + 1} time(s); "
        "the withheld decision is below instead of in a gate.",
    ]
    if kind == "plan" and plan_file:
        notes.append(f"Withheld plan: {plan_file}")
    for question in questions:
        prompt = question.get("question") if isinstance(question, Mapping) else None
        if isinstance(prompt, str) and prompt.strip():
            options = question.get("options") if isinstance(question, Mapping) else None
            labels = (
                ", ".join(
                    str(option.get("label") or "?")
                    for option in options
                    if isinstance(option, Mapping)
                )
                if isinstance(options, list)
                else ""
            )
            notes.append(
                f"Withheld question: {prompt.strip()}"
                + (f" (options: {labels})" if labels else "")
            )
    project = payload.get("project")
    bead_id = payload.get("bead_id")
    if isinstance(project, str) and isinstance(bead_id, str):
        notes.append(f"Stranded work: {project}:{bead_id}")
    files: list[str] = []
    if plan_file:
        files.append(plan_file)
    for key in ("last_turn_artifact_dir", "predecessor_artifacts_dir"):
        artifact_dir = payload.get(key)
        if isinstance(artifact_dir, str) and artifact_dir:
            files.append(artifact_dir)
            break
    state = str(incident.get("state") or "")
    key = f"escalation:boundary-fallback:{incident_id}"
    notification = Notification(
        id=str(uuid5(NAMESPACE_URL, f"sase:{key}")),
        timestamp=datetime.fromtimestamp(now, tz=UTC).isoformat(timespec="seconds"),
        sender="escalation_chop",
        icon="!",
        color="#D14343",
        notes=notes,
        files=files,
        tags=normalize_notification_tags(["escalation", "boundary", state or "failed"]),
        action_data={
            "incident_id": incident_id,
            "gate_id": gate_id,
            "kind": kind,
        },
        dedup_key=key,
    )
    reconcile_notification_rows([notification], refresh_files=True)


__all__ = [
    "MAX_BOUNDARY_GATE_RETRIES",
    "is_failed_unpublished_gate_turn",
    "is_failed_unpublished_member",
    "publish_inbox_fallback",
    "retry_gate_id",
]
