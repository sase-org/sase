"""Readopted-monitor supersession: file reads plus the Rust decision.

The Rust core owns the supersession policy; this adapter gathers typed
observations from durable markers and calls it. Reads go through the
existing ``sase.agent.staged_handoff`` readers so both flat on-disk markers
and nested scan rows agree via ``agent_session_turn_from_mapping``.

Pairing never follows a receipt path to discover members. Callers pair only
plausible failed starters with their local monitor children (the monitor's
``parent_timestamp`` equals the starter's ``timestamp`` in the same project
and session), then this adapter compares canonical paths on both sides.
Missing or malformed evidence fails closed: the starter stays blocking.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sase.core.staged_handoff import (
    StagedHandoffContractError,
    evaluate_readopted_monitor_supersession,
)

from ._artifact_state import artifact_dir_key
from ._types import ArtifactCandidate


def _canonical(value: str | None) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return artifact_dir_key(value.strip())
    except Exception:  # noqa: BLE001 - canonicalization failure fails closed.
        return value.strip() or None


def _read_starter_evidence(
    starter_dir: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, bool, bool]:
    """Return ``(stage, receipt, response_present, response_partial)``.

    Reads fresh on every call so a receipt that arrives after the monitor's
    done marker is visible on refresh. Missing files yield ``(None, None,
    False, False)``; malformed state raises and fails closed upstream.
    """
    try:
        from sase.agent.staged_handoff import (
            StagedHandoffError,
            read_adoption_receipt,
            read_staged_handoff,
            staged_response_is_partial,
        )
        from sase.agent._staged_handoff_store import read_staged_handoff_response
    except Exception:  # noqa: BLE001 - missing readers fail closed.
        return None, None, False, False

    try:
        stage = read_staged_handoff(starter_dir)
    except Exception:  # noqa: BLE001 - malformed stage fails closed.
        return None, None, False, False
    if stage is None:
        return None, None, False, False
    try:
        receipt = read_adoption_receipt(starter_dir)
    except Exception:  # noqa: BLE001 - malformed receipt fails closed.
        return None, None, False, False
    if receipt is None:
        return stage, None, False, False
    staged_id = stage.get("staged_id")
    if not isinstance(staged_id, str) or not staged_id:
        return None, None, False, False
    try:
        # Response presence distinguishes a completed provider reply from a
        # failed provider's recovery fallback; partial marks the fallback.
        from sase.agent._staged_handoff_store import path_exists
        from pathlib import Path

        response_path = Path(starter_dir) / ".sase_handoff_response.json"
        try:
            present = path_exists(response_path)
        except Exception:  # noqa: BLE001 - probe failure means no proof.
            present = False
        partial = False
        if present:
            try:
                partial = bool(
                    staged_response_is_partial(staged_id, artifacts_dir=starter_dir)
                )
            except StagedHandoffError:
                return stage, receipt, False, False
            try:
                text = read_staged_handoff_response(
                    staged_id, artifacts_dir=starter_dir
                )
            except StagedHandoffError:
                return stage, receipt, False, False
            present = text is not None
        return stage, receipt, bool(present), bool(partial)
    except Exception:  # noqa: BLE001 - response read failure fails closed.
        return stage, receipt, False, False


def _is_plausible_pair(
    starter: ArtifactCandidate,
    monitor: ArtifactCandidate,
) -> bool:
    """Return whether *monitor* could be *starter*'s readopted child."""
    if starter.remote or monitor.remote:
        return False
    if starter.turn_member_kind is not None:
        return False
    if not starter.has_done_marker or starter.outcome != "failed":
        return False
    if monitor.turn_member_kind != "monitor":
        return False
    if not monitor.has_done_marker:
        return False
    if not starter.timestamp or not monitor.parent_timestamp:
        return False
    if monitor.parent_timestamp != starter.timestamp:
        return False
    if not starter.project_name or not monitor.project_name:
        return False
    if starter.project_name != monitor.project_name:
        return False
    starter_session = starter.agent_session_name or ""
    monitor_session = monitor.agent_session_name or ""
    if not starter_session or not monitor_session:
        return False
    return starter_session == monitor_session


def _readopted_supersedes_starter(
    starter: ArtifactCandidate,
    monitor: ArtifactCandidate,
) -> bool:
    """Return whether *monitor* proves *starter* recovered via readoption."""
    if not _is_plausible_pair(starter, monitor):
        return False
    # Canonicalize both sides before any comparison; a symlinked ancestor
    # is not evidence of an attack.
    starter_dir = _canonical(starter.artifact_dir)
    monitor_dir = _canonical(monitor.artifact_dir)
    if starter_dir is None or monitor_dir is None:
        return False
    stage, receipt, response_present, response_partial = _read_starter_evidence(
        starter.artifact_dir
    )
    if stage is None or receipt is None:
        return False
    request: dict[str, Any] = {
        "schema_version": 1,
        "starter_name": starter.name,
        "starter_timestamp": starter.timestamp,
        "starter_project": starter.project_name,
        "starter_session": starter.agent_session_name or "",
        "starter_artifact_dir": starter_dir,
        "starter_parent_timestamp": starter.parent_timestamp,
        "starter_finished_at": starter.finished_at,
        "starter_outcome": starter.outcome or "",
        "starter_has_done_marker": bool(starter.has_done_marker),
        "starter_turn_kind": starter.turn_member_kind,
        "starter_remote": bool(starter.remote),
        "stage_record": stage,
        "receipt": receipt,
        "response_present": bool(response_present),
        "response_partial": bool(response_partial),
        "monitor_id": monitor.monitor_id or "",
        "monitor_artifact_dir": monitor_dir,
        "monitor_parent_timestamp": monitor.parent_timestamp or "",
        "monitor_project": monitor.project_name,
        "monitor_session": monitor.agent_session_name or "",
        "monitor_has_done_marker": bool(monitor.has_done_marker),
        "monitor_state": monitor.monitor_state or "",
        "monitor_settled": bool(monitor.monitor_settled),
        "monitor_exit_code": monitor.monitor_exit_code,
        "monitor_next_action": monitor.monitor_next_action,
        "monitor_completion_ref": monitor.monitor_completion_ref,
        "monitor_followup_outcome": monitor.turn_followup_outcome,
        "monitor_followup_agent": monitor.turn_followup_agent,
        "monitor_followup_error": monitor.monitor_followup_error,
        "monitor_remote": bool(monitor.remote),
    }
    try:
        decision = evaluate_readopted_monitor_supersession(request)
    except (StagedHandoffContractError, ValueError, TypeError):
        return False
    except Exception:  # noqa: BLE001 - Rust refusal fails closed.
        return False
    return bool(decision.get("supersede_starter"))


def readopted_superseded_starters(
    candidates: tuple[ArtifactCandidate, ...],
) -> frozenset[str]:
    """Return starter artifact dirs proven recovered by a readopted monitor.

    Pairs only plausible failed starters with their local monitor children.
    Reads each plausible starter's staged evidence fresh so a late receipt
    is visible on refresh; missing or malformed proof keeps the failure.
    """
    by_timestamp: dict[str, list[ArtifactCandidate]] = {}
    for candidate in candidates:
        by_timestamp.setdefault(candidate.timestamp, []).append(candidate)
    superseded: set[str] = set()
    for starter in candidates:
        if starter.turn_member_kind is not None:
            continue
        if not starter.has_done_marker or starter.outcome != "failed":
            continue
        if starter.remote:
            continue
        # Local monitor children share the starter's timestamp as parent.
        children = [
            other
            for other in candidates
            if other is not starter
            and other.turn_member_kind == "monitor"
            and other.parent_timestamp == starter.timestamp
        ]
        for monitor in children:
            if _readopted_supersedes_starter(starter, monitor):
                key = _canonical(starter.artifact_dir) or starter.artifact_dir
                superseded.add(key)
                break
    return frozenset(superseded)


__all__ = [
    "readopted_superseded_starters",
]
