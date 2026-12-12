"""Notification publishing for withheld escalation boundaries."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from sase.agent._escalation_publish_types import PublishedBoundary
from sase.agent.escalation_ledger import (
    claim_boundary_publishing,
    fail_incident,
    mark_boundary_published,
)


def publish_notification(
    incident: Mapping[str, Any],
    *,
    incident_id: str,
    gate_id: str,
    headline: str,
    now: float,
) -> PublishedBoundary:
    """Publish the notification boundary for *incident* exactly once."""
    trigger = str(incident.get("trigger") or "").strip()
    if trigger == "voluntary":
        fail_incident(incident_id, headline)
    claim = claim_boundary_publishing(incident_id, kind="notification")
    _write_boundary_notification(
        incident,
        incident_id=incident_id,
        headline=headline,
        now=now,
    )
    mark_boundary_published(incident_id)
    stored_id = gate_id
    if isinstance(claim, Mapping):
        stored = claim.get("gate_id")
        if isinstance(stored, str) and stored.strip():
            stored_id = stored.strip()
    return PublishedBoundary(
        kind="notification",
        gate_id=stored_id,
        created=True,
    )


def _write_boundary_notification(
    incident: Mapping[str, Any],
    *,
    incident_id: str,
    headline: str,
    now: float,
) -> None:
    from sase.notifications.models import Notification, normalize_notification_tags
    from sase.notifications.store import reconcile_notification_rows

    payload = incident.get("payload")
    payload = payload if isinstance(payload, Mapping) else {}
    notes = [
        f"Escalation boundary for incident {incident_id}",
        headline,
    ]
    project = payload.get("project")
    bead_id = payload.get("bead_id")
    if isinstance(project, str) and isinstance(bead_id, str):
        notes.append(f"Stranded work: {project}:{bead_id}")
    if incident.get("to_rung"):
        notes.append(f"Requested floor: {incident['to_rung']}")
    reason = payload.get("reason")
    if isinstance(reason, str) and reason.strip():
        notes.append(f"Voluntary reason: {reason.strip()}")
    files: list[str] = []
    for key in ("last_turn_artifact_dir", "predecessor_artifacts_dir"):
        artifact_dir = payload.get(key)
        if isinstance(artifact_dir, str) and artifact_dir:
            files.append(artifact_dir)
            break
    state = str(incident.get("state") or "")
    key = f"escalation:boundary:{incident_id}"
    notification = Notification(
        id=str(uuid5(NAMESPACE_URL, f"sase:{key}")),
        timestamp=datetime.fromtimestamp(now, tz=UTC).isoformat(timespec="seconds"),
        sender="escalation_chop",
        icon="!",
        color="#D14343",
        notes=notes,
        files=files,
        tags=normalize_notification_tags(["escalation", "boundary", state or "failed"]),
        action_data={"incident_id": incident_id},
        dedup_key=key,
    )
    reconcile_notification_rows([notification], refresh_files=True)


__all__ = [
    "publish_notification",
]
