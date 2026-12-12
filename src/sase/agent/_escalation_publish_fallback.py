"""Fallback-marker persistence for the withheld-boundary publisher."""

from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path
from typing import Any

_FALLBACK_FILENAME = "escalation_fallback.json"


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


def _write_escalation_fallback(
    artifacts_dir: str,
    *,
    staged_id: str,
    reason: str,
    questions: list[dict[str, Any]] | None = None,
    kind: str = "questions",
    plan_file: str | None = None,
    gate_artifacts_dir: str | None = None,
    incident_id: str | None = None,
    gate_id: str | None = None,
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
    if incident_id:
        payload["incident_id"] = incident_id
    if gate_id:
        payload["gate_id"] = gate_id
    path = Path(artifacts_dir) / _FALLBACK_FILENAME
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def maybe_write_fallback_intent(
    origin: str,
    *,
    incident: Mapping[str, Any],
    incident_id: str,
    gate_id: str,
    headline: str,
    staged_id: str | None,
    kind: str,
    questions: list[dict[str, Any]] | None = None,
    plan_file: str | None = None,
    gate_artifacts_dir: str | None = None,
) -> None:
    """Persist the fallback marker for *staged_id* when one is known."""
    marker_id = staged_id or str(incident.get("staged_identity") or "")
    if not marker_id:
        return
    _write_escalation_fallback(
        origin,
        staged_id=marker_id,
        reason=headline,
        kind=kind,
        questions=questions,
        plan_file=plan_file,
        gate_artifacts_dir=gate_artifacts_dir,
        incident_id=incident_id,
        gate_id=gate_id,
    )


__all__ = [
    "maybe_write_fallback_intent",
    "read_escalation_fallback",
]
