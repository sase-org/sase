"""Settle reserved non-strand incidents whose handoff was never adopted."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sase.agent.bead_cancel import canceled_start
from sase.agent.names import find_named_agent
from sase.agent.names._lookup_named import AgentNamedLookupUnavailable
from sase.scripts._escalation_chop_common import (
    SETTLEMENT_GRACE_SECONDS,
    Counts,
    incident_anchor,
)
from sase.scripts._escalation_chop_transitions import finish_failure


def _predecessor_artifacts_dir(incident: dict[str, Any]) -> str | None:
    payload = incident.get("payload")
    if isinstance(payload, dict):
        for key in ("predecessor_artifacts_dir", "last_turn_artifact_dir"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    predecessor = incident.get("predecessor")
    if isinstance(predecessor, str) and predecessor.strip():
        try:
            found = find_named_agent(predecessor.strip(), include_dead=True)
        except Exception:  # noqa: BLE001 - predecessor lookup is best-effort.
            found = None
        path = getattr(found, "artifacts_dir", None) if found is not None else None
        if isinstance(path, str) and path.strip():
            return path.strip()
    return None


def _predecessor_turn_ended(artifacts_dir: str | None) -> bool:
    if not artifacts_dir:
        return True
    root = Path(artifacts_dir)
    if not root.is_dir():
        return True
    try:
        meta_raw = json.loads((root / "agent_meta.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeError):
        return True
    if not isinstance(meta_raw, dict):
        return True
    try:
        from sase.agent.names._common import is_process_alive
    except Exception:  # noqa: BLE001 - fail open to settling past the grace.
        return True
    try:
        return not bool(is_process_alive(meta_raw, root))
    except Exception:  # noqa: BLE001 - fail open to settling past the grace.
        return True


def _staged_still_carries(artifacts_dir: str | None, incident: dict[str, Any]) -> bool:
    if not artifacts_dir:
        return False
    try:
        from sase.agent._staged_handoff_store import read_staged_handoff
    except Exception:  # noqa: BLE001 - without the store, do not settle.
        return True
    try:
        staged = read_staged_handoff(artifacts_dir)
    except Exception:  # noqa: BLE001 - malformed staged state must not settle.
        return True
    if not isinstance(staged, dict):
        return False
    staged_id = str(incident.get("staged_identity") or "")
    if staged_id and str(staged.get("staged_id") or "") == staged_id:
        return True
    payload = staged.get("payload")
    escalation = payload.get("escalation") if isinstance(payload, dict) else None
    if isinstance(escalation, dict) and str(escalation.get("incident_id") or "") == str(
        incident.get("incident_id") or ""
    ):
        return True
    return False


def _reserved_settle_reason(artifacts_dir: str | None) -> tuple[str, bool]:
    """Return (reason, stopped) for a never-adopted reserved incident."""
    if artifacts_dir:
        canceled = canceled_start(artifacts_dir)
        if canceled is not None:
            return f"escalation stopped: {canceled.reason}", True
        try:
            from sase.agent._user_kill_intent import has_user_kill_intent
        except Exception:  # noqa: BLE001 - fall through to the fail variant.
            has_user_kill_intent = None  # type: ignore[assignment]
        if has_user_kill_intent is not None:
            try:
                if bool(has_user_kill_intent(artifacts_dir)):
                    return "escalation stopped", True
            except Exception:  # noqa: BLE001 - fall through to the fail variant.
                pass
    return "escalation never adopted", False


def reconcile_reserved_non_strand(
    incident: dict[str, Any], *, now: float, counts: Counts
) -> bool:
    incident_id = str(incident.get("incident_id") or "")
    anchor = incident_anchor(incident)
    if anchor is None or now - anchor < SETTLEMENT_GRACE_SECONDS:
        counts.deferred += 1
        return False
    successor_name = str(incident.get("successor") or "").strip()
    if successor_name:
        try:
            successor = find_named_agent(successor_name, include_dead=True)
        except AgentNamedLookupUnavailable as exc:
            counts.deferred += 1
            counts.warnings.append(f"{incident_id}: successor lookup incomplete: {exc}")
            return False
        except Exception as exc:  # noqa: BLE001 - keep the incident for a later pass.
            counts.deferred += 1
            counts.warnings.append(f"{incident_id}: successor lookup failed: {exc}")
            return False
        if successor is not None:
            return False
    artifacts_dir = _predecessor_artifacts_dir(incident)
    if not _predecessor_turn_ended(artifacts_dir):
        counts.deferred += 1
        return False
    if _staged_still_carries(artifacts_dir, incident):
        counts.deferred += 1
        return False
    reason, stopped = _reserved_settle_reason(artifacts_dir)
    finish_failure(incident_id, reason, stopped=stopped, counts=counts, now=now)
    return False
