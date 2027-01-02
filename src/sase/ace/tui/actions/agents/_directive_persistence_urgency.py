"""Save an urgency level that was picked for an agent's turn."""

from __future__ import annotations

from pathlib import Path

from sase.core.agent_artifact_index_lifecycle import (
    update_agent_artifact_index_for_marker_mutation,
)
from sase.core.runner_slots import recorded_agent_role
from sase.core.runner_slots.role_capacity import TYPED_CAPACITY_KEYS
from sase.core.runner_slots.role_grant import queued_role_grant
from sase.core.runner_slots.urgency import (
    URGENCY_CAPACITY_KEY,
    URGENCY_JOB,
    URGENCY_LEVEL_KEY,
    URGENCY_PICKED_KEY,
    URGENCY_PRIORITY_KEY,
    URGENCY_SOURCE_KEY,
    URGENCY_TYPED,
    turn_covering_level,
    urgency_config,
)

from ._directive_persistence_io import read_json_object, write_json_file
from ._directive_persistence_models import UrgencyPatch


def pick_turn_urgency(artifacts_path: Path, patch: UrgencyPatch) -> bool:
    """Save the level on the turn and, while it is queued, on its marker.

    The turn's runner takes the level from the metadata at its next queue check, and
    a later turn takes it from there as from a typed one. Returns whether the queue
    marker changed too.
    """
    meta = _save_level(artifacts_path, patch)
    marked = _mark_queued_turn(artifacts_path, patch, meta)
    update_agent_artifact_index_for_marker_mutation(str(artifacts_path))
    return marked


def _save_level(artifacts_path: Path, patch: UrgencyPatch) -> dict[str, object]:
    meta_path = artifacts_path / "agent_meta.json"
    meta = read_json_object(meta_path)
    # A level picked in a session that a job started still covers all its turns.
    source = (
        URGENCY_JOB if meta.get(URGENCY_SOURCE_KEY) == URGENCY_JOB else URGENCY_TYPED
    )
    meta.pop(URGENCY_LEVEL_KEY, None)
    meta.pop(URGENCY_SOURCE_KEY, None)
    if patch.level is not None:
        meta[URGENCY_LEVEL_KEY] = patch.level
        meta[URGENCY_SOURCE_KEY] = source
    meta[URGENCY_PICKED_KEY] = True
    if patch.clear_capacity:
        for key in TYPED_CAPACITY_KEYS:
            meta.pop(key, None)
    if patch.clear_priority:
        meta.pop("wait_priority", None)
    write_json_file(meta_path, meta)
    return meta


def _mark_queued_turn(
    artifacts_path: Path, patch: UrgencyPatch, meta: dict[str, object]
) -> bool:
    """Name the new level on a queued turn's marker, until its next check."""
    from sase.core.agent_directive_lock import runner_slot_marker_lock

    covering = turn_covering_level(
        meta,
        urgency_config().table,
        role=recorded_agent_role(meta),
        borrowed=queued_role_grant(meta) is not None,
    )
    waiting_path = artifacts_path / "waiting.json"
    with runner_slot_marker_lock():
        marker = read_json_object(waiting_path)
        if "slot_requested_at" not in marker:
            return False
        derived = bool(
            marker.get("queue_capacity_from_role") or marker.get(URGENCY_CAPACITY_KEY)
        )
        if patch.clear_capacity and not derived:
            for key in TYPED_CAPACITY_KEYS:
                marker.pop(key, None)
            # This is how an edit says that it removed the limit.
            marker["queue_capacity_explicit"] = False
            derived = True
        if patch.clear_priority:
            marker["wait_priority_explicit"] = False
        for key in (URGENCY_LEVEL_KEY, URGENCY_CAPACITY_KEY, URGENCY_PRIORITY_KEY):
            marker.pop(key, None)
        if covering is not None:
            marker[URGENCY_LEVEL_KEY] = covering
            if derived:
                marker[URGENCY_CAPACITY_KEY] = True
            if marker.get("wait_priority_explicit") is not True:
                marker[URGENCY_PRIORITY_KEY] = True
        write_json_file(waiting_path, marker)
    return True


__all__ = ["pick_turn_urgency"]
