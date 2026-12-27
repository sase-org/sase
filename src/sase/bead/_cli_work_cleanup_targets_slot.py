"""Classification of every owner behind one bead-work slot."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from sase.agent.names._registry_entries import is_agent_session_container_kind
from sase.bead._cli_work_cleanup_targets_record import (
    classify_artifact_record,
    classify_stale_registry_owner,
)
from sase.bead._cli_work_cleanup_targets_views import (
    AgentOwnerView,
    normalized_path_key,
    record_agent_name,
)
from sase.bead.cli_work_cleanup_types import BeadWorkSlot, CleanupTarget
from sase.bead.cli_work_name_cleanup import ForcedReuseCleanupError

if TYPE_CHECKING:
    from sase.core.agent_scan_wire import AgentArtifactRecordWire


def classify_slot_owner(
    slot: BeadWorkSlot,
    owner: dict[str, object],
    *,
    bead_assignees: dict[str, str],
    view: AgentOwnerView,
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

    records = slot_owner_records(slot.owner_name, owner, view)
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
        artifact_key = normalized_path_key(getattr(record, "artifact_dir", ""))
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


def slot_owner_records(
    owner_name: str,
    owner: dict[str, object],
    view: AgentOwnerView,
) -> tuple[AgentArtifactRecordWire, ...]:
    """Return the artifacts that *owner*'s registry entry and its name lead to."""
    records_by_key: dict[str, AgentArtifactRecordWire] = {}
    owner_record = _record_for_owner(owner, view)
    if owner_record is not None:
        records_by_key[
            normalized_path_key(getattr(owner_record, "artifact_dir", ""))
        ] = owner_record
    for record in view.records_for_agent_name(owner_name):
        records_by_key[normalized_path_key(getattr(record, "artifact_dir", ""))] = (
            record
        )
    return tuple(records_by_key[key] for key in sorted(records_by_key))


def _owner_artifact_key(owner: dict[str, object]) -> str:
    artifacts_dir = owner.get("artifacts_dir")
    return normalized_path_key(artifacts_dir) if isinstance(artifacts_dir, str) else ""


def _record_for_owner(
    owner: dict[str, object],
    view: AgentOwnerView,
) -> AgentArtifactRecordWire | None:
    artifacts_dir = owner.get("artifacts_dir")
    if not isinstance(artifacts_dir, str) or not artifacts_dir:
        return None
    return view.records_by_artifact_dir.get(normalized_path_key(artifacts_dir))


def _classify_agent_session_owner(
    slot: BeadWorkSlot,
    *,
    bead_assignees: dict[str, str],
    view: AgentOwnerView,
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
        owner_name = record_agent_name(member) or slot.owner_name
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
    view: AgentOwnerView,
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
