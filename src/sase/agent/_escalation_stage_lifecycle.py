"""Incident lifecycle operations used by escalation handoff consumers."""

from __future__ import annotations

from collections.abc import Mapping

from sase.agent.escalation_ledger import (
    apply_incident_event,
    incident_by_id,
    stamp_event,
)
from sase.agent.escalation_lineage import read_escalation_lineage
from sase.agent.staged_handoff import read_staged_handoff
from sase.agent._escalation_stage_shared import FORWARD_CATEGORY_DEFAULT


def forward_escalation_incident(
    incident_id: str | None,
    *,
    category: str | None = None,
) -> None:
    """Record forwarding after the corresponding human-facing handoff is durable."""
    if not incident_id:
        return
    incident = incident_by_id(incident_id)
    if incident is None or incident.get("state") not in {"reserved", "launched"}:
        return
    apply_incident_event(
        stamp_event(
            {
                "event": "forward",
                "incident_id": incident_id,
                "category": category or FORWARD_CATEGORY_DEFAULT,
            }
        ),
        current=incident,
    )


def maybe_resolve_escalation_incident(artifacts_dir: str) -> None:
    """Mark a launched incident resolved when the successor chain finishes."""
    staged = read_staged_handoff(artifacts_dir)
    if isinstance(staged, Mapping) and staged.get("kind") in {
        "questions",
        "plan",
        "pipe",
        "gate",
        "monitor",
    }:
        return
    lineage = read_escalation_lineage(artifacts_dir)
    if lineage is None:
        return
    incident = incident_by_id(lineage.incident_id)
    if (
        incident is None
        or incident.get("state") != "launched"
        or incident.get("trigger") == "strand"
    ):
        return
    apply_incident_event(
        stamp_event(
            {
                "event": "resolve",
                "incident_id": str(incident.get("incident_id") or ""),
            }
        ),
        current=incident,
    )
