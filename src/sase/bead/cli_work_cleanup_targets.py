"""Owner discovery and target classification for bead-work cleanup."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

from sase.bead.cli_work_cleanup_holds import (
    held_cleanup_target,
    returning_cleanup_target,
)
from sase.bead.cli_work_cleanup_types import (
    BeadWorkSlot,
    CleanupAction,
    CleanupTarget,
)
from sase.agent.names._registry_entries import is_agent_session_container_kind
from sase.bead.cli_work_name_cleanup import ForcedReuseCleanupError

if TYPE_CHECKING:
    from sase.core.agent_identity_facade import AgentIdentitySnapshot
    from sase.core.agent_scan_wire import AgentArtifactRecordWire

type _OwnerMembership = Literal["registry", "session", "clan"]


def _is_agent_session_membership(membership: _OwnerMembership) -> bool:
    """Return whether *membership* names agent-session ownership."""
    return membership == "session"


class OwnerRecordLookup(Protocol):
    """Minimal owner view needed to classify one targeted artifact."""

    @property
    def identity(self) -> AgentIdentitySnapshot: ...

    def records_for_agent_name(
        self, name: str
    ) -> tuple[AgentArtifactRecordWire, ...]: ...


@dataclass(frozen=True)
class _AgentOwnerView:
    """Indexed agent artifacts used to classify registered owners."""

    records_by_artifact_dir: dict[str, AgentArtifactRecordWire]
    records_by_name_key: dict[str, tuple[AgentArtifactRecordWire, ...]]
    agent_session_members_by_key: dict[str, tuple[AgentArtifactRecordWire, ...]]
    clan_members_by_key: dict[str, tuple[AgentArtifactRecordWire, ...]]
    identity: AgentIdentitySnapshot

    def records_for_agent_name(self, name: str) -> tuple[AgentArtifactRecordWire, ...]:
        from sase.core.agent_identity_facade import current_owner_agent_name_key

        key = current_owner_agent_name_key(name, self.identity)
        return self.records_by_name_key.get(key, ())


def load_agent_owner_view() -> _AgentOwnerView:
    """Scan agent artifacts and index them by owner container."""
    from sase.agent.launch_timing import active_launch_timing_recorder
    from sase.core.agent_identity_facade import (
        AgentIdentitySnapshot,
        current_owner_agent_name_key,
    )
    from sase.core.agent_scan_facade import scan_agent_artifacts
    from sase.core.agent_scan_wire import AgentArtifactScanOptionsWire
    from sase.core.paths import sase_projects_dir

    identity = AgentIdentitySnapshot.current()
    snapshot = scan_agent_artifacts(
        sase_projects_dir(),
        AgentArtifactScanOptionsWire(
            include_prompt_step_markers=False,
            only_workflow_dirs=("ace-run",),
        ),
    )
    timer = active_launch_timing_recorder()
    if timer is not None:
        timer.mark(
            "owner_discovery_counts",
            full_scans=1,
            parsed_source_files=len(snapshot.records),
        )
    records_by_artifact_dir: dict[str, AgentArtifactRecordWire] = {}
    records_by_name: dict[str, list[AgentArtifactRecordWire]] = {}
    agent_session_members: dict[str, list[AgentArtifactRecordWire]] = {}
    clan_members: dict[str, list[AgentArtifactRecordWire]] = {}
    for record in snapshot.records:
        records_by_artifact_dir[_normalized_path_key(record.artifact_dir)] = record
        record_name = _record_agent_name(record)
        if record_name:
            name_key = current_owner_agent_name_key(record_name, identity)
            records_by_name.setdefault(name_key, []).append(record)
        meta = record.agent_meta
        if meta is None:
            continue
        agent_session_name = meta.agent_session or (
            meta.workflow_name if meta.agent_session_role else None
        )
        if agent_session_name:
            key = current_owner_agent_name_key(agent_session_name, identity)
            agent_session_members.setdefault(key, []).append(record)
        if meta.agent_clan:
            key = current_owner_agent_name_key(meta.agent_clan, identity)
            clan_members.setdefault(key, []).append(record)

    return _AgentOwnerView(
        records_by_artifact_dir=records_by_artifact_dir,
        records_by_name_key={
            key: tuple(value) for key, value in records_by_name.items()
        },
        agent_session_members_by_key={
            key: tuple(value) for key, value in agent_session_members.items()
        },
        clan_members_by_key={key: tuple(value) for key, value in clan_members.items()},
        identity=identity,
    )


def lookup_registry_entry_without_rebuild(
    name: str,
    *,
    identity: AgentIdentitySnapshot,
    entries: Mapping[str, object] | None = None,
) -> dict[str, object] | None:
    """Resolve one registry entry without rebuilding the index."""
    loaded = entries
    if loaded is None:
        from sase.agent.names._registry_store import read_registry, registry_path

        data = read_registry(registry_path())
        if data is None:
            return None
        raw_entries = data.get("entries")
        if not isinstance(raw_entries, dict):
            return None
        loaded = raw_entries
    from sase.core.agent_identity_facade import (
        current_owner_agent_name_lookup_candidates,
    )

    for candidate in current_owner_agent_name_lookup_candidates(name, identity):
        entry = loaded.get(candidate)
        if isinstance(entry, dict):
            return dict(entry)
    return None


@dataclass(frozen=True)
class TargetedOwnerLookup:
    """Resolve assignee records by scanning at most one artifact directory."""

    identity: AgentIdentitySnapshot

    def records_for_agent_name(self, name: str) -> tuple[AgentArtifactRecordWire, ...]:
        owner = lookup_registry_entry_without_rebuild(name, identity=self.identity)
        if owner is None or owner.get("container_kind"):
            return ()
        artifacts_dir = owner.get("artifacts_dir")
        if not isinstance(artifacts_dir, str) or not artifacts_dir:
            return ()
        from sase.core.agent_scan_facade import scan_agent_artifact_dirs
        from sase.core.agent_scan_wire import AgentArtifactScanOptionsWire
        from sase.core.paths import sase_projects_dir

        snapshot = scan_agent_artifact_dirs(
            sase_projects_dir(),
            [artifacts_dir],
            AgentArtifactScanOptionsWire(include_prompt_step_markers=False),
        )
        return tuple(snapshot.records)


def _normalized_path_key(value: object) -> str:
    return str(Path(str(value)).expanduser().resolve(strict=False))


def classify_slot_owner(
    slot: BeadWorkSlot,
    owner: dict[str, object],
    *,
    bead_assignees: dict[str, str],
    view: _AgentOwnerView,
) -> tuple[CleanupTarget, ...] | None:
    """Classify one registered name as preserved or safe to clean up."""
    container_kind = owner.get("container_kind")
    # legacy agent-family spelling: pre-rename registries still store "family".
    if is_agent_session_container_kind(container_kind):
        return _classify_agent_session_owner(
            slot,
            bead_assignees=bead_assignees,
            view=view,
        )
    if container_kind == "clan":
        return _classify_clan_owner(
            slot,
            bead_assignees=bead_assignees,
            view=view,
        )

    records = _concrete_records_for_owner(slot.owner_name, owner, view)
    if not records:
        return (
            classify_stale_registry_owner(
                slot,
                owner,
                bead_assignees=bead_assignees,
                view=view,
            ),
        )

    owner_key = _owner_artifact_key(owner)
    targets: list[CleanupTarget] = []
    for record in records:
        artifact_key = _normalized_path_key(getattr(record, "artifact_dir", ""))
        try:
            target = classify_artifact_record(
                slot,
                record,
                owner_name=slot.owner_name,
                bead_assignees=bead_assignees,
                membership="registry",
                view=view,
            )
        except ForcedReuseCleanupError as exc:
            targets.append(
                _blocked_target(
                    slot,
                    owner_name=slot.owner_name,
                    detail=str(exc),
                    artifacts_dir=str(getattr(record, "artifact_dir", "")),
                    generation=str(getattr(record, "timestamp", "")),
                )
            )
            continue
        if target.preserved and artifact_key != owner_key:
            targets.append(
                _blocked_target(
                    slot,
                    owner_name=slot.owner_name,
                    detail=(
                        f"running duplicate owner for bead {slot.expected_bead_id} "
                        f"at {getattr(record, 'artifact_dir', '')} prevents "
                        "broad forced reuse cleanup"
                    ),
                    artifacts_dir=target.artifacts_dir,
                    generation=target.generation,
                )
            )
            continue
        targets.append(target)

    if any(target.blocked for target in targets):
        return tuple(targets)
    if any(target.preserved for target in targets):
        return tuple(target for target in targets if target.preserved)
    return tuple(targets)


def _concrete_records_for_owner(
    owner_name: str,
    owner: dict[str, object],
    view: _AgentOwnerView,
) -> tuple[AgentArtifactRecordWire, ...]:
    records_by_key: dict[str, AgentArtifactRecordWire] = {}
    owner_record = _record_for_owner(owner, view)
    if owner_record is not None:
        records_by_key[
            _normalized_path_key(getattr(owner_record, "artifact_dir", ""))
        ] = owner_record
    for record in view.records_for_agent_name(owner_name):
        records_by_key[_normalized_path_key(getattr(record, "artifact_dir", ""))] = (
            record
        )
    return tuple(records_by_key[key] for key in sorted(records_by_key))


def _owner_artifact_key(owner: dict[str, object]) -> str:
    artifacts_dir = owner.get("artifacts_dir")
    return _normalized_path_key(artifacts_dir) if isinstance(artifacts_dir, str) else ""


def _record_for_owner(
    owner: dict[str, object],
    view: _AgentOwnerView,
) -> AgentArtifactRecordWire | None:
    artifacts_dir = owner.get("artifacts_dir")
    if not isinstance(artifacts_dir, str) or not artifacts_dir:
        return None
    return view.records_by_artifact_dir.get(_normalized_path_key(artifacts_dir))


def _classify_agent_session_owner(
    slot: BeadWorkSlot,
    *,
    bead_assignees: dict[str, str],
    view: _AgentOwnerView,
) -> tuple[CleanupTarget, ...]:
    from sase.core.agent_identity_facade import current_owner_agent_name_key

    key = current_owner_agent_name_key(slot.owner_name, view.identity)
    members = view.agent_session_members_by_key.get(key, ())
    if not members:
        return (
            CleanupTarget(
                name=slot.owner_name,
                action="RELEASE",
                current_state="stale",
                detail=f"orphaned agent-session reservation for bead {slot.expected_bead_id}",
                expected_bead_id=slot.expected_bead_id,
                slot_id=slot.slot_id,
            ),
        )

    member_targets: list[CleanupTarget] = []
    for member in members:
        owner_name = _record_agent_name(member) or slot.owner_name
        try:
            member_targets.append(
                classify_artifact_record(
                    slot,
                    member,
                    owner_name=owner_name,
                    bead_assignees=bead_assignees,
                    membership="session",
                    view=view,
                )
            )
        except ForcedReuseCleanupError as exc:
            member_targets.append(
                _blocked_target(
                    slot,
                    owner_name=owner_name,
                    detail=str(exc),
                    artifacts_dir=str(getattr(member, "artifact_dir", "")),
                    generation=str(getattr(member, "timestamp", "")),
                )
            )
    classified = tuple(member_targets)
    if any(target.blocked for target in classified):
        return classified
    if any(target.preserved for target in classified):
        preserved = next(target for target in classified if target.preserved)
        return (
            replace(
                preserved,
                name=slot.owner_name,
                detail=f"agent-session member {preserved.name} {preserved.detail}",
            ),
        )
    return classified


def _classify_clan_owner(
    slot: BeadWorkSlot,
    *,
    bead_assignees: dict[str, str],
    view: _AgentOwnerView,
) -> tuple[CleanupTarget, ...] | None:
    from sase.core.agent_identity_facade import current_owner_agent_name_key

    key = current_owner_agent_name_key(slot.owner_name, view.identity)
    members = view.clan_members_by_key.get(key, ())
    if members and slot.allow_populated_clan_skip:
        return None
    if members:
        raise ForcedReuseCleanupError(
            f"agent name '{slot.owner_name}' is reserved by a populated clan "
            "container and cannot be force-reused; retry after the concrete "
            "member finishes or dismiss the conflicting clan"
        )
    return (
        CleanupTarget(
            name=slot.owner_name,
            action="RELEASE",
            current_state="stale",
            detail=f"orphaned clan reservation for bead {slot.expected_bead_id}",
            expected_bead_id=slot.expected_bead_id,
            slot_id=slot.slot_id,
        ),
    )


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
        elif _record_agent_name(record) is None:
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
    path = owner.get("bundle_path") or owner.get("artifacts_dir")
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
    )


def _record_agent_name(record: AgentArtifactRecordWire) -> str | None:
    meta = getattr(record, "agent_meta", None)
    value = getattr(meta, "name", None)
    return value if isinstance(value, str) and value else None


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


def _blocked_target(
    slot: BeadWorkSlot,
    *,
    owner_name: str,
    detail: str,
    artifacts_dir: str = "",
    generation: str = "",
) -> CleanupTarget:
    return CleanupTarget(
        name=owner_name,
        action="BLOCKED",
        current_state="blocked",
        detail=detail,
        expected_bead_id=slot.expected_bead_id,
        slot_id=slot.slot_id,
        artifacts_dir=artifacts_dir,
        generation=generation,
    )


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

        record_name = _record_agent_name(record)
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
