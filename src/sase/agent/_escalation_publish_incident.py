"""Incident-payload parsing for the withheld-boundary publisher."""

from __future__ import annotations

from collections.abc import Mapping
import json
from typing import Any


def questions_from_incident(incident: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return the withheld questions carried by *incident*."""
    payload = incident.get("payload")
    if not isinstance(payload, Mapping):
        return []
    raw = payload.get("questions_json")
    if raw is None:
        raw = payload.get("questions")
    return _coerce_questions(raw)


def _coerce_questions(raw: object) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return []
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
    return []


def plan_draft_from_incident(incident: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return the withheld plan draft carried by *incident*, if any."""
    payload = incident.get("payload")
    if not isinstance(payload, Mapping):
        return None
    draft = payload.get("plan_draft")
    if isinstance(draft, Mapping):
        draft_path = draft.get("draft_path")
        tier = draft.get("tier")
        if (
            isinstance(draft_path, str)
            and draft_path.strip()
            and tier in {"tale", "epic", "legend"}
        ):
            association = draft.get("bead_association")
            rank = draft.get("asker_rank")
            if not isinstance(rank, dict):
                rank = payload.get("asker_rank")
            return {
                "draft_path": draft_path.strip(),
                "tier": tier,
                "bead_association": dict(association)
                if isinstance(association, Mapping)
                else {},
                "asker_rank": rank if isinstance(rank, dict) else None,
            }
    path = payload.get("plan_path")
    tier = payload.get("plan_tier")
    if (
        isinstance(path, str)
        and path.strip()
        and isinstance(tier, str)
        and tier.strip()
    ):
        normalized = tier.strip()
        if normalized in {"epic", "epic_plan"}:
            mapped = "epic"
        elif normalized in {"legend", "legend_plan"}:
            mapped = "legend"
        else:
            mapped = "tale"
        rank = payload.get("asker_rank")
        return {
            "draft_path": path.strip(),
            "tier": mapped,
            "bead_association": {},
            "asker_rank": rank if isinstance(rank, dict) else None,
        }
    return None


def asker_rank(incident: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return the asker rank carried by *incident*, if any."""
    payload = incident.get("payload")
    if not isinstance(payload, Mapping):
        return None
    rank = payload.get("asker_rank")
    if isinstance(rank, dict):
        return rank
    draft = payload.get("plan_draft")
    if isinstance(draft, Mapping):
        nested = draft.get("asker_rank")
        if isinstance(nested, dict):
            return nested
    return None


__all__ = [
    "asker_rank",
    "plan_draft_from_incident",
    "questions_from_incident",
]
