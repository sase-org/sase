"""Durable escalation-incident ledger under the SASE state home."""

from __future__ import annotations

from collections.abc import Mapping
import math
from pathlib import Path
import threading
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from sase.agent._staged_handoff_store import now_rfc3339
from sase.core.escalation_facade import (
    apply_escalation_incident_transition,
    escalation_episode_budget,
    escalation_episode_key,
    escalation_incident_wire_schema_version,
)
from sase.core.paths import sase_subdir
from sase.notification_gates.durability import (
    atomic_write_json,
    file_lock,
    read_json_object,
)

LEDGER_DIRNAME = "escalation_incidents"
LEDGER_FILENAME = "ledger.json"
LOCK_FILENAME = "ledger.lock"
_LEDGER_SCHEMA_VERSION = 1


class EpisodeAlreadyReserved(RuntimeError):
    """A different incident already owns the requested escalation episode."""

    def __init__(self, incident: Mapping[str, Any]) -> None:
        self.incident = dict(incident)
        incident_id = str(self.incident.get("incident_id") or "<unknown>")
        super().__init__(f"escalation episode is already reserved by {incident_id}")


def _ledger_root() -> Path:
    return sase_subdir(LEDGER_DIRNAME)


def _ledger_path() -> Path:
    return _ledger_root() / LEDGER_FILENAME


def _lock_path() -> Path:
    return _ledger_root() / LOCK_FILENAME


def _empty_ledger() -> dict[str, Any]:
    return {
        "schema_version": _LEDGER_SCHEMA_VERSION,
        "incidents": [],
        "strand_rollout_cutoffs": {},
        "published_boundaries": [],
        "publishing_claims": {},
        "duplicate_launch_replays": [],
    }


def _read_ledger_unlocked() -> dict[str, Any]:
    path = _ledger_path()
    if not path.exists():
        return _empty_ledger()
    try:
        raw = read_json_object(path)
    except Exception:
        return _empty_ledger()
    incidents = raw.get("incidents")
    if not isinstance(incidents, list):
        return _empty_ledger()
    raw_cutoffs = raw.get("strand_rollout_cutoffs")
    cutoffs = (
        {
            key: float(value)
            for key, value in raw_cutoffs.items()
            if isinstance(key, str)
            and key
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(float(value))
        }
        if isinstance(raw_cutoffs, dict)
        else {}
    )
    raw_published = raw.get("published_boundaries")
    published = (
        sorted(
            {
                item.strip()
                for item in raw_published
                if isinstance(item, str) and item.strip()
            }
        )
        if isinstance(raw_published, list)
        else []
    )
    return {
        "schema_version": _LEDGER_SCHEMA_VERSION,
        "incidents": [item for item in incidents if isinstance(item, dict)],
        "strand_rollout_cutoffs": cutoffs,
        "published_boundaries": published,
        "publishing_claims": _normalize_publishing_claims(raw.get("publishing_claims")),
        "duplicate_launch_replays": [
            dict(item)
            for item in raw.get("duplicate_launch_replays", [])
            if isinstance(item, dict)
        ]
        if isinstance(raw.get("duplicate_launch_replays", []), list)
        else [],
    }


_ledger_cache_guard = threading.Lock()
_ledger_cache: tuple[str, int, int, dict[str, Any]] | None = None


def _invalidate_ledger_cache() -> None:
    global _ledger_cache
    with _ledger_cache_guard:
        _ledger_cache = None


def _cached_ledger() -> dict[str, Any]:
    """Return the ledger for presentation reads without taking the file lock.

    Cache key is ``(path, mtime_ns, size)``. A hanging writer must never stall
    the Agents-tab loader.
    """
    global _ledger_cache
    path = _ledger_path()
    try:
        stat = path.stat()
    except OSError:
        return _empty_ledger()
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    with _ledger_cache_guard:
        cached = _ledger_cache
        if (
            cached is not None
            and cached[0] == key[0]
            and cached[1] == key[1]
            and cached[2] == key[2]
        ):
            return cached[3]
    ledger = _read_ledger_unlocked()
    with _ledger_cache_guard:
        _ledger_cache = (key[0], key[1], key[2], ledger)
        return ledger


def _write_ledger_unlocked(ledger: Mapping[str, Any]) -> None:
    atomic_write_json(
        _ledger_path(),
        {
            "schema_version": _LEDGER_SCHEMA_VERSION,
            "incidents": list(ledger.get("incidents") or []),
            "strand_rollout_cutoffs": dict(ledger.get("strand_rollout_cutoffs") or {}),
            "published_boundaries": sorted(
                set(ledger.get("published_boundaries") or ())
            ),
            "publishing_claims": _normalize_publishing_claims(
                ledger.get("publishing_claims")
            ),
            "duplicate_launch_replays": list(
                ledger.get("duplicate_launch_replays") or []
            ),
        },
    )
    _invalidate_ledger_cache()


def list_incidents() -> list[dict[str, Any]]:
    """Return a snapshot of the escalation incident ledger."""
    with file_lock(_lock_path()):
        return [dict(item) for item in _read_ledger_unlocked()["incidents"]]


def list_duplicate_launch_replays() -> list[dict[str, Any]]:
    """Return timestamps for duplicate launch deliveries rejected as replays."""
    with file_lock(_lock_path()):
        return [
            dict(item)
            for item in _read_ledger_unlocked().get("duplicate_launch_replays", [])
        ]


def eligibility_ledger_view() -> dict[str, list[dict[str, Any]]]:
    """Return the small ledger wire consumed by core strand eligibility."""
    return {
        "incidents": [
            {
                "incident_id": str(item.get("incident_id") or ""),
                "episode_key": dict(item.get("episode_key") or {}),
                "state": item.get("state"),
            }
            for item in list_incidents()
            if isinstance(item.get("episode_key"), dict) and item.get("incident_id")
        ]
    }


def arm_strand_rollout_cutoff(project: str, *, now: float) -> tuple[float, bool]:
    """Persist a project's rollout cutoff once; return ``(cutoff, newly_armed)``."""
    wanted = project.strip()
    if not wanted:
        raise ValueError("project is required to arm a strand rollout cutoff")
    if isinstance(now, bool) or not isinstance(now, (int, float)):
        raise ValueError("rollout cutoff must be a numeric timestamp")
    cutoff_now = float(now)
    if not math.isfinite(cutoff_now):
        raise ValueError("rollout cutoff must be finite")
    with file_lock(_lock_path()):
        ledger = _read_ledger_unlocked()
        cutoffs = dict(ledger.get("strand_rollout_cutoffs") or {})
        existing = cutoffs.get(wanted)
        if isinstance(existing, (int, float)) and not isinstance(existing, bool):
            return float(existing), False
        cutoffs[wanted] = cutoff_now
        ledger["strand_rollout_cutoffs"] = cutoffs
        _write_ledger_unlocked(ledger)
        return cutoff_now, True


def strand_rollout_cutoff(project: str) -> float | None:
    """Read a project's strand rollout cutoff without arming or writing it."""
    wanted = project.strip()
    if not wanted:
        return None
    with file_lock(_lock_path()):
        cutoffs = _read_ledger_unlocked().get("strand_rollout_cutoffs")
        value = cutoffs.get(wanted) if isinstance(cutoffs, Mapping) else None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            number = float(value)
            return number if math.isfinite(number) else None
    return None


def _normalize_publishing_claims(raw: object) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        return {}
    claims: dict[str, dict[str, Any]] = {}
    for key, value in raw.items():
        if isinstance(key, str) and key.strip() and isinstance(value, dict):
            claims[key.strip()] = dict(value)
    return claims


def boundary_gate_id(incident_id: str) -> str:
    """Return the deterministic gate identity for *incident_id*."""
    return str(uuid5(NAMESPACE_URL, f"sase:escalation:boundary:{incident_id.strip()}"))


def publishing_claim_for(incident_id: str) -> dict[str, Any] | None:
    """Return the durable publishing claim for *incident_id*, if any."""
    wanted = incident_id.strip()
    if not wanted:
        return None
    with file_lock(_lock_path()):
        claims = _normalize_publishing_claims(
            _read_ledger_unlocked().get("publishing_claims")
        )
        claim = claims.get(wanted)
        return dict(claim) if isinstance(claim, dict) else None


def claim_boundary_publishing(
    incident_id: str,
    *,
    kind: str,
    archived_plan_path: str | None = None,
) -> dict[str, Any] | None:
    """Record a publishing claim under the ledger lock.

    An existing claim keeps its ``gate_id``. Missing optional fields are
    filled in; already-set fields are left alone.
    """
    wanted = incident_id.strip()
    if not wanted:
        return None
    with file_lock(_lock_path()):
        ledger = _read_ledger_unlocked()
        claims = _normalize_publishing_claims(ledger.get("publishing_claims"))
        existing = claims.get(wanted)
        if isinstance(existing, dict):
            claim = dict(existing)
            if archived_plan_path and not claim.get("archived_plan_path"):
                claim["archived_plan_path"] = archived_plan_path
            if kind and not claim.get("kind"):
                claim["kind"] = kind
        else:
            claim = {
                "gate_id": boundary_gate_id(wanted),
                "kind": kind,
                "claimed_at": now_rfc3339(),
            }
            if archived_plan_path:
                claim["archived_plan_path"] = archived_plan_path
        claims[wanted] = claim
        ledger["publishing_claims"] = claims
        _write_ledger_unlocked(ledger)
        return dict(claim)


def update_publishing_claim(
    incident_id: str,
    **fields: Any,
) -> dict[str, Any] | None:
    """Merge *fields* into an existing publishing claim."""
    wanted = incident_id.strip()
    if not wanted:
        return None
    with file_lock(_lock_path()):
        ledger = _read_ledger_unlocked()
        claims = _normalize_publishing_claims(ledger.get("publishing_claims"))
        existing = claims.get(wanted)
        if not isinstance(existing, dict):
            return None
        claim = dict(existing)
        for key, value in fields.items():
            if value is not None:
                claim[key] = value
        claims[wanted] = claim
        ledger["publishing_claims"] = claims
        _write_ledger_unlocked(ledger)
        return dict(claim)


def mark_boundary_published(incident_id: str) -> bool:
    """Remember an incident boundary notification after its durable upsert."""
    wanted = incident_id.strip()
    if not wanted:
        return False
    with file_lock(_lock_path()):
        ledger = _read_ledger_unlocked()
        published = set(ledger.get("published_boundaries") or ())
        if wanted in published:
            return False
        published.add(wanted)
        ledger["published_boundaries"] = sorted(published)
        _write_ledger_unlocked(ledger)
        return True


def boundary_was_published(incident_id: str) -> bool:
    """Return whether the chop already published this incident's boundary."""
    wanted = incident_id.strip()
    if not wanted:
        return False
    with file_lock(_lock_path()):
        return wanted in set(_read_ledger_unlocked().get("published_boundaries") or ())


def _replace_incident(ledger: dict[str, Any], incident: Mapping[str, Any]) -> None:
    incident_id = str(incident.get("incident_id") or "")
    incidents = list(ledger.get("incidents") or [])
    replaced = False
    next_incidents: list[dict[str, Any]] = []
    for item in incidents:
        if isinstance(item, dict) and str(item.get("incident_id") or "") == incident_id:
            next_incidents.append(dict(incident))
            replaced = True
        elif isinstance(item, dict):
            next_incidents.append(item)
    if not replaced:
        next_incidents.append(dict(incident))
    ledger["incidents"] = next_incidents


def _episode_budget_unlocked(
    episode_key: Mapping[str, Any], ledger: Mapping[str, Any]
) -> dict[str, Any]:
    """Ask core whether *episode_key* is present in the current ledger snapshot."""
    return escalation_episode_budget(
        {
            "schema_version": escalation_incident_wire_schema_version(),
            "episode_key": dict(episode_key),
            "ledger": {
                "incidents": [
                    {
                        "incident_id": str(item.get("incident_id") or ""),
                        "episode_key": dict(item.get("episode_key") or {}),
                        "state": item.get("state"),
                    }
                    for item in ledger.get("incidents", [])
                    if isinstance(item, Mapping)
                    and isinstance(item.get("episode_key"), Mapping)
                    and item.get("incident_id")
                ]
            },
        }
    )


def _incident_from_ledger(
    ledger: Mapping[str, Any], incident_id: str
) -> dict[str, Any] | None:
    for item in ledger.get("incidents", []):
        if (
            isinstance(item, Mapping)
            and str(item.get("incident_id") or "") == incident_id
        ):
            return dict(item)
    return None


def incident_by_id(incident_id: str) -> dict[str, Any] | None:
    """Return the ledgered incident with *incident_id*, if any."""
    wanted = incident_id.strip()
    if not wanted:
        return None
    with file_lock(_lock_path()):
        for item in _read_ledger_unlocked()["incidents"]:
            if str(item.get("incident_id") or "") == wanted:
                return dict(item)
    return None


def episode_key_for(
    *,
    trigger: str,
    session_id: str | None = None,
    project: str | None = None,
    bead_id: str | None = None,
    stranded_since: float | None = None,
) -> dict[str, Any]:
    """Build a core episode key for *trigger*."""
    request: dict[str, Any] = {
        "schema_version": escalation_incident_wire_schema_version(),
        "trigger": trigger,
    }
    if session_id:
        request["session_id"] = session_id
    if project:
        request["project"] = project
    if bead_id:
        request["bead_id"] = bead_id
    if stranded_since is not None:
        request["stranded_since"] = stranded_since
    return escalation_episode_key(request)


def incident_for_episode(episode_key: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return the ledgered incident for *episode_key*, if any."""
    with file_lock(_lock_path()):
        ledger = _read_ledger_unlocked()
        budget = _episode_budget_unlocked(episode_key, ledger)
        existing = budget.get("existing_incident_id")
        if not isinstance(existing, str) or not existing:
            return None
        return _incident_from_ledger(ledger, existing)


def session_incident_count(session_id: str) -> int:
    """Return how many incidents are ledgered for *session_id*."""
    wanted = session_id.strip()
    if not wanted:
        return 0
    count = 0
    with file_lock(_lock_path()):
        for item in _read_ledger_unlocked()["incidents"]:
            key = item.get("episode_key")
            if (
                isinstance(key, dict)
                and key.get("kind") == "session_boundary"
                and str(key.get("session_id") or "").strip() == wanted
            ):
                count += 1
    return count


def apply_incident_event(
    event: Mapping[str, Any],
    *,
    current: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Apply *event* under the ledger lock and persist the resulting incident."""
    with file_lock(_lock_path()):
        return _apply_incident_event_unlocked(
            _read_ledger_unlocked(), event, current=current
        )


def _apply_incident_event_unlocked(
    ledger: dict[str, Any],
    event: Mapping[str, Any],
    *,
    current: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Apply *event* to *ledger* and persist it; the caller holds the ledger lock."""
    incident_id = str(event.get("incident_id") or "")
    if event.get("event") == "reserve" and isinstance(
        event.get("episode_key"), Mapping
    ):
        budget = _episode_budget_unlocked(event["episode_key"], ledger)
        existing_id = budget.get("existing_incident_id")
        if isinstance(existing_id, str) and existing_id and existing_id != incident_id:
            existing = _incident_from_ledger(ledger, existing_id)
            if existing is not None:
                raise EpisodeAlreadyReserved(existing)
    if current is None and incident_id:
        for item in ledger["incidents"]:
            if str(item.get("incident_id") or "") == incident_id:
                current = item
                break
    request: dict[str, Any] = {
        "schema_version": escalation_incident_wire_schema_version(),
        "event": dict(event),
    }
    if current is not None:
        request["current"] = dict(current)
    result = apply_escalation_incident_transition(request)
    incident = result.get("incident")
    if not isinstance(incident, dict):
        raise RuntimeError("sase_core_rs incident transition returned no incident")
    _replace_incident(ledger, incident)
    if event.get("event") == "launch" and result.get("replayed") is True:
        ledger.setdefault("duplicate_launch_replays", []).append(
            {
                "incident_id": incident_id,
                "trigger": incident.get("trigger"),
                "at": event.get("at") or now_rfc3339(),
            }
        )
    _write_ledger_unlocked(ledger)
    return dict(result)


def stamp_event(event: dict[str, Any]) -> dict[str, Any]:
    """Return *event* with ``at`` filled when missing."""
    if not event.get("at"):
        event = dict(event)
        event["at"] = now_rfc3339()
    return event


_TERMINAL_STATES = frozenset(
    {"failed", "resolved", "forwarded", "cancelled", "fail_open"}
)
_LIVE_STATES = frozenset({"reserved", "launched"})
_BOUNDARY_TRIGGERS = frozenset(
    {"question", "tale_plan", "epic_plan", "legend_plan", "voluntary"}
)


def list_active_boundary_incidents() -> list[dict[str, Any]]:
    """Return reserved or launched question/plan/voluntary incidents.

    Call from a loader worker. Reads through an mtime+size cache without
    the ledger file lock so a hanging writer cannot stall the Agents
    loader. A stale or unreadable ledger must not block the agent list.
    """
    try:
        incidents = _cached_ledger()["incidents"]
    except Exception:
        return []
    active: list[dict[str, Any]] = []
    for item in incidents:
        if not isinstance(item, dict):
            continue
        if item.get("state") not in _LIVE_STATES:
            continue
        if str(item.get("trigger") or "") not in _BOUNDARY_TRIGGERS:
            continue
        active.append(dict(item))
    return active


def cancel_incident(incident_id: str, reason: str) -> dict[str, Any] | None:
    """Move *incident_id* to ``cancelled`` when it is still live."""
    incident = incident_by_id(incident_id)
    if incident is None:
        return None
    if incident.get("state") in _TERMINAL_STATES:
        return dict(incident)
    return apply_incident_event(
        stamp_event(
            {
                "event": "cancel",
                "incident_id": incident_id,
                "reason": reason,
            }
        ),
        current=incident,
    )


def fail_incident(incident_id: str, reason: str) -> dict[str, Any] | None:
    """Move *incident_id* to ``failed`` when it is still live."""
    incident = incident_by_id(incident_id)
    if incident is None:
        return None
    if incident.get("state") in _TERMINAL_STATES:
        return dict(incident)
    return apply_incident_event(
        stamp_event(
            {
                "event": "fail",
                "incident_id": incident_id,
                "reason": reason,
            }
        ),
        current=incident,
    )


def launch_incident(
    *,
    incident_id: str,
    staged_identity: str,
    launch_identity: str,
    successor: str,
) -> dict[str, Any] | None:
    """Move *incident_id* to ``launched`` with the successor identity.

    Housekeeping re-delivers launches of old handoffs. When the incident already
    ended and this exact launch is the one it recorded, the delivery is
    redundant: the stored incident is returned as a replay and the ledger is left
    alone. Any other launch goes to core, which rejects real conflicts.

    The lookup, the replay check, and the transition share one ledger lock, so a
    settlement that lands first is never overwritten by a stale launch.
    """
    wanted = incident_id.strip()
    if not wanted:
        return None
    with file_lock(_lock_path()):
        ledger = _read_ledger_unlocked()
        incident = _incident_from_ledger(ledger, wanted)
        if incident is None:
            return None
        if incident.get("state") in _TERMINAL_STATES and _recorded_launch_matches(
            incident,
            staged_identity=staged_identity,
            launch_identity=launch_identity,
        ):
            return {
                "schema_version": escalation_incident_wire_schema_version(),
                "incident": incident,
                "replayed": True,
            }
        return _apply_incident_event_unlocked(
            ledger,
            stamp_event(
                {
                    "event": "launch",
                    "incident_id": wanted,
                    "staged_identity": staged_identity,
                    "launch_identity": launch_identity,
                    "successor": successor,
                }
            ),
            current=incident,
        )


def _recorded_launch_matches(
    incident: Mapping[str, Any], *, staged_identity: str, launch_identity: str
) -> bool:
    """Return whether *incident* recorded this same nonempty launch."""
    staged = staged_identity.strip()
    launch = launch_identity.strip()
    return bool(
        staged
        and launch
        and str(incident.get("staged_identity") or "").strip() == staged
        and str(incident.get("launch_identity") or "").strip() == launch
    )


__all__ = [
    "EpisodeAlreadyReserved",
    "LEDGER_DIRNAME",
    "apply_incident_event",
    "arm_strand_rollout_cutoff",
    "boundary_gate_id",
    "boundary_was_published",
    "cancel_incident",
    "claim_boundary_publishing",
    "eligibility_ledger_view",
    "episode_key_for",
    "fail_incident",
    "incident_by_id",
    "incident_for_episode",
    "list_incidents",
    "list_duplicate_launch_replays",
    "launch_incident",
    "list_active_boundary_incidents",
    "mark_boundary_published",
    "publishing_claim_for",
    "session_incident_count",
    "stamp_event",
    "strand_rollout_cutoff",
    "update_publishing_claim",
]
