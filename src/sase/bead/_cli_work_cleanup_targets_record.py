"""Classification of one concrete or stale owner for bead-work cleanup."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from sase.bead._cli_work_cleanup_targets_views import (
    OwnerRecordLookup,
    record_agent_name,
)
from sase.bead.cli_work_cleanup_holds import (
    held_cleanup_target,
    returning_cleanup_target,
)
from sase.bead.cli_work_cleanup_types import (
    BeadWorkSlot,
    CleanupAction,
    CleanupTarget,
)
from sase.bead.cli_work_name_cleanup import ForcedReuseCleanupError

if TYPE_CHECKING:
    from sase.core.agent_identity_facade import AgentIdentitySnapshot
    from sase.core.agent_scan_wire import AgentArtifactRecordWire

type _OwnerMembership = Literal["registry", "session", "clan"]


def _is_agent_session_membership(membership: _OwnerMembership) -> bool:
    """Return whether *membership* names agent-session ownership."""
    return membership == "session"


def classify_artifact_record(
    slot: BeadWorkSlot,
    record: AgentArtifactRecordWire,
    *,
    owner_name: str,
    bead_assignees: dict[str, str],
    membership: _OwnerMembership,
    view: OwnerRecordLookup,
) -> CleanupTarget:
    _require_record_association(
        slot,
        record,
        owner_name=owner_name,
        membership=membership,
        identity=view.identity,
    )
    held = held_cleanup_target(
        slot,
        owner_name=owner_name,
        identity=view.identity,
        artifacts_dir=str(getattr(record, "artifact_dir", "")),
    )
    if held is not None:
        return held
    preserved = _resolve_assignee_conflict(
        slot,
        owner_name=owner_name,
        bead_assignees=bead_assignees,
        view=view,
    )
    if preserved is not None:
        return preserved
    returning = _returning_target(slot, record, owner_name=owner_name)
    if returning is not None:
        return returning

    try:
        current_state = _record_current_state(record)
    except ForcedReuseCleanupError:
        raise ForcedReuseCleanupError(
            f"agent owner '{owner_name}' at {record.artifact_dir} has unknown "
            f"live state via {_membership_via(membership, slot)}"
        ) from None
    detail = f"for bead {slot.expected_bead_id} at {record.artifact_dir}"
    if not _record_bead_ids(record):
        if _is_agent_session_membership(membership):
            detail += " (no bead metadata; matched by agent session membership)"
        elif membership == "clan":
            detail += " (no bead metadata; matched by clan membership)"
        elif record_agent_name(record) is None:
            detail += (
                " (no agent identity metadata; boot-failed launch "
                "owned by its registry reservation)"
            )
        else:
            detail += " (no bead metadata; matched by registry owner name)"
    generation = str(getattr(record, "timestamp", ""))
    artifacts_dir = str(getattr(record, "artifact_dir", ""))
    if current_state == "WAITING":
        action: CleanupAction = "KILL"
    elif current_state.startswith("FAILED"):
        action = "REMOVE"
    elif _record_is_live(record):
        action = "PRESERVE"
    else:
        action = "REMOVE"
    return CleanupTarget(
        name=owner_name,
        action=action,
        current_state=current_state,
        detail=detail,
        expected_bead_id=slot.expected_bead_id,
        slot_id=slot.slot_id,
        artifacts_dir=artifacts_dir,
        generation=generation,
    )


def _returning_target(
    slot: BeadWorkSlot, record: AgentArtifactRecordWire, *, owner_name: str
) -> CleanupTarget | None:
    meta = getattr(record, "agent_meta", None)
    return returning_cleanup_target(
        slot,
        owner_name=owner_name,
        artifacts_dir=str(getattr(record, "artifact_dir", "")),
        process_identity=getattr(meta, "process_identity", None) or "",
        generation=str(getattr(record, "timestamp", "")),
    )


def classify_stale_registry_owner(
    slot: BeadWorkSlot,
    owner: dict[str, object],
    *,
    bead_assignees: dict[str, str],
    view: OwnerRecordLookup,
) -> CleanupTarget:
    preserved = _resolve_assignee_conflict(
        slot,
        owner_name=slot.owner_name,
        bead_assignees=bead_assignees,
        view=view,
    )
    if preserved is not None:
        return preserved
    state = owner.get("state")
    current_state = (
        state
        if isinstance(state, str) and state not in {"active", "done"}
        else "completed"
        if state == "done"
        else "interrupted"
    )
    bundle_path = owner.get("bundle_path")
    path = bundle_path or owner.get("artifacts_dir")
    detail = (
        f"for bead {slot.expected_bead_id} at {path}"
        if isinstance(path, str) and path
        else f"stored owner for bead {slot.expected_bead_id}"
    )
    return CleanupTarget(
        name=slot.owner_name,
        action="REMOVE",
        current_state=current_state,
        detail=detail,
        expected_bead_id=slot.expected_bead_id,
        slot_id=slot.slot_id,
        bundle_path=bundle_path if isinstance(bundle_path, str) else "",
    )


def _record_bead_ids(record: AgentArtifactRecordWire) -> set[str]:
    meta = getattr(record, "agent_meta", None)
    if meta is None:
        return set()
    return {
        value
        for value in (
            getattr(meta, "bead_id", None),
            getattr(meta, "phase_bead_id", None),
            getattr(meta, "epic_bead_id", None),
        )
        if isinstance(value, str) and value
    }


def _bead_ids_related(left: str, right: str) -> bool:
    return left == right or left.startswith(f"{right}.") or right.startswith(f"{left}.")


def _membership_via(membership: _OwnerMembership, slot: BeadWorkSlot) -> str:
    if _is_agent_session_membership(membership):
        return f"agent session {slot.owner_name}"
    if membership == "clan":
        return f"clan {slot.owner_name}"
    return f"registry owner {slot.owner_name}"


def _require_record_association(
    slot: BeadWorkSlot,
    record: AgentArtifactRecordWire,
    *,
    owner_name: str,
    membership: _OwnerMembership,
    identity: AgentIdentitySnapshot,
) -> None:
    bead_ids = _record_bead_ids(record)
    if slot.expected_bead_id in bead_ids:
        return
    if any(_bead_ids_related(observed, slot.expected_bead_id) for observed in bead_ids):
        return
    if not bead_ids:
        if _is_agent_session_membership(membership) or membership == "clan":
            return
        from sase.core.agent_identity_facade import current_owner_agent_name_key

        record_name = record_agent_name(record)
        if record_name and current_owner_agent_name_key(
            record_name, identity
        ) == current_owner_agent_name_key(owner_name, identity):
            return
        # A nameless record reached via registry membership was located
        # through the owner's artifacts_dir pointer, so the reservation
        # itself is the association.
        if record_name is None and membership == "registry":
            return
    observed = ", ".join(sorted(bead_ids)) or "none"
    artifact = str(getattr(record, "artifact_dir", "")) or "unknown artifact directory"
    raise ForcedReuseCleanupError(
        f"agent owner '{owner_name}' is not associated with expected bead "
        f"{slot.expected_bead_id}; observed bead association(s): {observed}; "
        f"artifact {artifact} via {_membership_via(membership, slot)}"
    )


def _resolve_assignee_conflict(
    slot: BeadWorkSlot,
    *,
    owner_name: str,
    bead_assignees: dict[str, str],
    view: OwnerRecordLookup,
) -> CleanupTarget | None:
    assignee = bead_assignees.get(slot.expected_bead_id, "")
    if not assignee:
        return None
    from sase.core.agent_identity_facade import (
        agent_name_ancestors,
        current_owner_agent_name_key,
    )

    identity = view.identity
    allowed = {owner_name, slot.owner_name}
    if slot.launch_name:
        allowed.add(slot.launch_name)
    assignee_key = current_owner_agent_name_key(assignee, identity)
    allowed_keys = {current_owner_agent_name_key(name, identity) for name in allowed}
    if assignee_key in allowed_keys:
        return None
    sibling_keys = {
        current_owner_agent_name_key(name, identity)
        for name in slot.allowed_bead_assignees
    }
    if assignee_key in sibling_keys:
        return None
    ancestor_keys = {
        current_owner_agent_name_key(ancestor, identity)
        for ancestor in agent_name_ancestors(assignee, identity)
    }
    if not sibling_keys.isdisjoint(ancestor_keys):
        return None
    if allowed_keys.isdisjoint(ancestor_keys):
        raise ForcedReuseCleanupError(
            f"bead {slot.expected_bead_id} is assigned to {assignee}, which does "
            f"not match the relaunch owner {owner_name}"
        )
    held = held_cleanup_target(
        slot, owner_name=owner_name, held_name=assignee, identity=identity
    )
    if held is not None:
        return replace(held, detail=f"retry {assignee} {held.detail}")
    for record in view.records_for_agent_name(assignee):
        returning = _returning_target(slot, record, owner_name=assignee)
        if returning is not None:
            return replace(
                returning,
                name=owner_name,
                detail=f"retry {assignee} {returning.detail}",
            )
        if not _record_is_live(record):
            continue
        return CleanupTarget(
            name=owner_name,
            action="PRESERVE",
            current_state=_record_current_state(record),
            detail=(f"live retry {assignee} is working bead {slot.expected_bead_id}"),
            expected_bead_id=slot.expected_bead_id,
            slot_id=slot.slot_id,
            artifacts_dir=str(getattr(record, "artifact_dir", "")),
            generation=str(getattr(record, "timestamp", "")),
        )
    return None


def _record_current_state(record: AgentArtifactRecordWire) -> str:
    done = getattr(record, "done", None)
    if getattr(record, "has_done_marker", False):
        outcome = getattr(done, "outcome", None)
        if outcome == "failed":
            return "FAILED"
        if isinstance(outcome, str) and outcome:
            return outcome.upper()
        return "DONE"
    if _record_is_live(record):
        from sase.agent.running_listing import active_status_for_record

        status = active_status_for_record(record)
        if status:
            return status
        raise ForcedReuseCleanupError(
            f"agent owner at {record.artifact_dir} has unknown live state"
        )
    return "interrupted"


def _record_is_live(record: AgentArtifactRecordWire) -> bool:
    if getattr(record, "has_done_marker", False):
        return False
    meta = getattr(record, "agent_meta", None)
    if meta is None:
        return False
    meta_dict: dict[str, object] = {}
    pid = getattr(meta, "pid", None)
    if pid is not None:
        meta_dict["pid"] = pid
    stopped_at = getattr(meta, "stopped_at", None)
    if stopped_at is not None:
        meta_dict["stopped_at"] = stopped_at
    process_identity = getattr(meta, "process_identity", None)
    if process_identity is not None:
        meta_dict["process_identity"] = process_identity
    from sase.agent.names import is_process_alive

    return is_process_alive(meta_dict, Path(str(record.artifact_dir)))
