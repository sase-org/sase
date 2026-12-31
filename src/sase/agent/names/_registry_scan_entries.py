"""Entry construction and collision handling for registry source scans."""

from __future__ import annotations

from collections.abc import Mapping
import re
from pathlib import Path
from typing import Any

from sase.agent.names._common import extract_auto_name_prefix, strip_dismissed_prefix
from sase.agent.names._registry_entries import (
    AGENT_SESSION_CONTAINER_KIND,
    CARRIED_RESERVATION_KINDS,
    imported_v1_entry_provenance,
    imported_v2_entry_provenance,
    is_agent_session_container_kind,
    local_entry_provenance,
)
from sase.core.agent_identity_facade import (
    AgentIdentitySnapshot,
    AgentOwnerIdentity,
    globalize_agent_name,
    globalize_owned_agent_name,
    present_agent_name,
)

_HISTORICAL_V1_MACHINE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")

_OwnerKey = tuple[str, str] | None


class SourceEntries(dict[str, dict[str, Any]]):
    """Entries under construction, with an index of their collision owners.

    One name can have thousands of owners, so searching the stored list for
    each new one would dominate a rebuild.
    """

    def __init__(self) -> None:
        super().__init__()
        self._owner_keys: dict[int, tuple[list[Any], set[_OwnerKey]]] = {}

    def owner_keys(self, collision_owners: list[Any]) -> set[_OwnerKey]:
        """Return the identities in *collision_owners*, to be kept up to date."""
        # The stored list keeps its id from being reused.
        known = self._owner_keys.get(id(collision_owners))
        if known is None:
            known = (collision_owners, _collision_owner_keys(collision_owners))
            self._owner_keys[id(collision_owners)] = known
        return known[1]


def _collision_owner_keys(collision_owners: list[Any]) -> set[_OwnerKey]:
    return {
        _entry_owner_identity(owner)
        for owner in collision_owners
        if isinstance(owner, dict)
    }


def add_owner_names(
    entries: dict[str, dict[str, Any]],
    names: set[str],
    owner: dict[str, Any],
    provenance_payload: dict[str, Any],
    identity: AgentIdentitySnapshot,
) -> None:
    for name in names:
        _add_owner_name(
            entries,
            name,
            owner,
            provenance_payload,
            identity,
            reservation_kind="claimed",
        )
        prefix = extract_auto_name_prefix(name, identity=identity)
        if prefix is None:
            continue
        # A rebuild preserves the spelling already stored in the artifact.
        # Qualified artifacts therefore derive qualified auto-prefix entries,
        # while legacy bare artifacts remain bare instead of being migrated.
        stored_prefix = _stored_prefix_for_historical_name(name, prefix, identity)
        if stored_prefix not in names:
            _add_owner_name(
                entries,
                stored_prefix,
                owner,
                provenance_payload,
                identity,
                reservation_kind="auto_prefix",
            )


def add_owner_clan(
    entries: dict[str, dict[str, Any]],
    clan: tuple[str, str] | None,
    owner: dict[str, Any],
    provenance_payload: dict[str, Any],
    identity: AgentIdentitySnapshot,
) -> None:
    if clan is None:
        return
    name, generation = clan
    entry = {
        **owner,
        **_entry_provenance(name, provenance_payload, identity),
        "name": name,
        "reservation_kind": "clan",
        "container_kind": "clan",
        "clan_generation": generation,
    }
    existing = entries.get(name)
    if not isinstance(existing, dict):
        entries[name] = entry
        return
    if promote_container_over_auto_prefix(entries, name, entry):
        return
    if existing.get("container_kind") == "clan":
        if existing.get("reservation_kind") == "planned_clan" and (
            _entry_owner_identity(existing) == _entry_owner_identity(entry)
        ):
            entries[name] = entry
        return
    _add_owner_name(
        entries,
        name,
        owner,
        provenance_payload,
        identity,
        reservation_kind="claimed",
    )


def add_owner_agent_session(
    entries: dict[str, dict[str, Any]],
    name: str | None,
    owner: dict[str, Any],
    provenance_payload: dict[str, Any],
    identity: AgentIdentitySnapshot,
) -> None:
    if name is None:
        return
    entry = {
        **owner,
        **_entry_provenance(name, provenance_payload, identity),
        "name": name,
        "reservation_kind": AGENT_SESSION_CONTAINER_KIND,
        "container_kind": AGENT_SESSION_CONTAINER_KIND,
    }
    existing = entries.get(name)
    if not isinstance(existing, dict):
        entries[name] = entry
        return
    if promote_container_over_auto_prefix(entries, name, entry):
        return
    if is_agent_session_container_kind(existing.get("container_kind")):
        return
    if _entry_owner_identity(existing) == _entry_owner_identity(entry):
        entries[name] = entry
        return
    _add_owner_name(
        entries,
        name,
        owner,
        provenance_payload,
        identity,
        reservation_kind="claimed",
    )


def _add_owner_name(
    entries: dict[str, dict[str, Any]],
    name: str,
    owner: dict[str, Any],
    provenance_payload: dict[str, Any],
    identity: AgentIdentitySnapshot,
    *,
    reservation_kind: str,
) -> None:
    entry = {
        **owner,
        **_entry_provenance(name, provenance_payload, identity),
        "name": name,
        "reservation_kind": reservation_kind,
    }
    existing = entries.get(name)
    if not isinstance(existing, dict):
        entries[name] = entry
        return
    _append_collision_owner(entries, existing, entry)


def promote_container_over_auto_prefix(
    entries: dict[str, dict[str, Any]],
    name: str,
    entry: dict[str, Any],
) -> bool:
    existing = entries.get(name)
    if not isinstance(existing, dict):
        return False
    if existing.get("reservation_kind") != "auto_prefix":
        return False
    previous_collision_owners = existing.get("collision_owners")
    displaced = dict(existing)
    displaced.pop("collision_owners", None)
    entries[name] = entry
    _append_collision_owner(entries, entry, displaced)
    if isinstance(previous_collision_owners, list):
        for owner_entry in previous_collision_owners:
            if isinstance(owner_entry, dict):
                _append_collision_owner(entries, entry, owner_entry)
    return True


def _append_collision_owner(
    entries: dict[str, dict[str, Any]],
    existing: dict[str, Any],
    entry: dict[str, Any],
) -> None:
    new_identity = _entry_owner_identity(entry)
    if _entry_owner_identity(existing) == new_identity:
        return
    collision_owners = existing.setdefault("collision_owners", [])
    if not isinstance(collision_owners, list):
        collision_owners = []
        existing["collision_owners"] = collision_owners
    known = (
        entries.owner_keys(collision_owners)
        if isinstance(entries, SourceEntries)
        else _collision_owner_keys(collision_owners)
    )
    if new_identity in known:
        return
    known.add(new_identity)
    collision_owners.append(entry)


def entry_is_covered(stored: object, derived: Mapping[str, Any]) -> bool:
    """Return whether the *stored* entry already accounts for a *derived* one.

    A container stands for all of its members and names only the first of them.
    Any other owner has to be recorded, as the first one or as a collision. A
    planned reservation does not count, because its launch can still take it back.
    """
    if (
        not isinstance(stored, dict)
        or stored.get("reservation_kind") in CARRIED_RESERVATION_KINDS
    ):
        return False
    container_kind = derived.get("container_kind")
    if container_kind is not None and container_kind == stored.get("container_kind"):
        return True
    known = {_entry_owner_identity(stored)}
    collision_owners = stored.get("collision_owners")
    if isinstance(collision_owners, list):
        known |= _collision_owner_keys(collision_owners)
    owners = [derived, *derived.get("collision_owners", ())]
    return all(_entry_owner_identity(owner) in known for owner in owners)


def _entry_provenance(
    name: str,
    payload: dict[str, Any],
    identity: AgentIdentitySnapshot,
) -> dict[str, Any]:
    source_owner = source_owner_from_payload(payload)
    canonical_global_name = payload.get("canonical_global_name")
    digest = payload.get("imported_digest")
    if not isinstance(digest, str):
        digest = payload.get("imported_snapshot_digest")
    if (
        source_owner is not None
        and isinstance(canonical_global_name, str)
        and canonical_global_name
        and isinstance(digest, str)
    ):
        return imported_v2_entry_provenance(
            source_owner,
            canonical_global_name,
            digest,
        )
    source_machine = payload.get("imported_from_machine")
    if isinstance(source_machine, str) and source_machine:
        return imported_v1_entry_provenance(
            source_machine,
            digest if isinstance(digest, str) else "",
        )
    return local_entry_provenance(name, identity)


def localize_payload_name(
    name: str,
    payload: dict[str, Any],
    identity: AgentIdentitySnapshot,
) -> str | None:
    """Return *name*'s locally-correct spelling for its payload's provenance.

    Sync preserves an imported artifact's ``name`` field as an already
    localized spelling, but other name fields on the same payload
    (``workflow_name``, agent session, clan) keep the source machine's bare
    spelling. Registering a bare spelling as a local claim would squat every
    locally-allocated name beneath it, so every payload-derived name must be
    localized through the same import provenance before it reaches the
    registry. Returns ``None`` when the name cannot be localized, so the
    caller drops it instead of registering a squatting spelling.
    """
    source_owner = source_owner_from_payload(payload)
    if source_owner is not None:
        return _localize_v2_payload_name(name, source_owner, identity)
    source_machine = payload.get("imported_from_machine")
    if isinstance(source_machine, str) and source_machine:
        return _localize_v1_payload_name(name, source_machine)
    return name


def _localize_v2_payload_name(
    name: str,
    source_owner: AgentOwnerIdentity,
    identity: AgentIdentitySnapshot,
) -> str | None:
    destination = identity.owner
    if destination is None:
        try:
            return globalize_agent_name(name, source_owner)
        except ValueError:
            return None
    if source_owner == destination:
        return name
    same_user = source_owner.username == destination.username
    root = (
        f"{source_owner.machine_name}."
        if same_user
        else f"{source_owner.username}.{source_owner.machine_name}."
    )
    if name.startswith(root):
        return name
    try:
        global_name = globalize_agent_name(name, source_owner)
    except ValueError:
        return None
    if same_user:
        source_root = f"{source_owner.username}.{source_owner.machine_name}."
        if not global_name.startswith(source_root):
            return None
        return f"{source_owner.machine_name}.{global_name[len(source_root) :]}"
    return global_name


def _localize_v1_payload_name(name: str, source_machine: str) -> str | None:
    if _HISTORICAL_V1_MACHINE_RE.fullmatch(source_machine) is None:
        return None
    if source_machine.startswith(".") or "\x00" in source_machine:
        return None
    qualified = (
        name if name.startswith(f"{source_machine}.") else f"{source_machine}.{name}"
    )
    if not _safe_historical_path_component(qualified):
        return None
    core_name = strip_dismissed_prefix(qualified)
    if (
        not core_name.startswith(f"{source_machine}.")
        or core_name == f"{source_machine}."
    ):
        return None
    return qualified


def _safe_historical_path_component(value: object) -> bool:
    if not isinstance(value, str) or not value:
        return False
    if value in {".", ".."} or value.startswith("."):
        return False
    if "\x00" in value or "/" in value or "\\" in value:
        return False
    return value == Path(value).name


def source_owner_from_payload(
    payload: dict[str, Any],
) -> AgentOwnerIdentity | None:
    value = payload.get("source_owner")
    if not isinstance(value, dict):
        value = payload.get("imported_source_owner")
    if not isinstance(value, dict):
        return None
    username = value.get("username")
    machine_name = value.get("machine_name")
    if not isinstance(username, str) or not isinstance(machine_name, str):
        return None
    return AgentOwnerIdentity(username, machine_name)


def _stored_prefix_for_historical_name(
    name: str,
    prefix: str,
    identity: AgentIdentitySnapshot,
) -> str:
    """Keep an auto-prefix beside the historical artifact's exact spelling."""
    owner = identity.owner
    if owner is None or present_agent_name(name, identity) == name:
        return prefix
    if name.startswith(f"{owner.username}.{owner.machine_name}."):
        return globalize_owned_agent_name(prefix, identity)
    if name.startswith(f"{owner.machine_name}."):
        return f"{owner.machine_name}.{prefix}"
    return prefix


def _entry_owner_identity(entry: Mapping[str, Any]) -> _OwnerKey:
    source = entry.get("source")
    if source == "artifact":
        artifacts_dir = entry.get("artifacts_dir")
        if isinstance(artifacts_dir, str) and artifacts_dir:
            return source, artifacts_dir
    if source == "dismissed_bundle":
        bundle_path = entry.get("bundle_path")
        if isinstance(bundle_path, str) and bundle_path:
            return source, bundle_path
    return None
