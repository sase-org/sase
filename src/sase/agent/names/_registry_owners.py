"""Who owns a few exact names, without deriving all the others.

Only a wipe or a rebuild needs this, so the TUI does not load it at startup.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
import os
from pathlib import Path
from typing import Any

from sase.agent.names._registry_entries import (
    CARRIED_RESERVATION_KINDS,
    REGISTRY_ORIGIN_LOCAL,
    entry_owner_missing,
)
from sase.agent.names._registry_scan_collectors import (
    add_artifact_entries,
    collect_inflight_claim_entries,
    collect_owner_namespace_entries,
    collect_planned_reservation_entries,
    collect_single_bundle_entries,
    payload_has_identity,
)
from sase.agent.names._registry_scan_entries import SourceEntries
from sase.agent.names._registry_scan_payloads import (
    PROVENANCE_FIELDS,
    agent_session_from_payload,
    clan_from_payload,
    read_present_json_object,
)
from sase.agent.names._registry_sources import NameSources
from sase.agent.names._registry_store import (
    SCAN_VERSION,
    read_registry,
    registry_path,
)
from sase.core.agent_identity_facade import (
    AgentIdentitySnapshot,
    current_owner_agent_name_lookup_candidates,
)


def scanned_owners_of(
    names: Collection[str], sources: NameSources
) -> dict[str, dict[str, Any]]:
    """Return the entries of *names* in a registry that is up to date with *sources*.

    This is as good as a rebuild for a few exact names, without its work for all
    the others and without a write that every other launch has to wait for.
    """
    identity = AgentIdentitySnapshot.current()
    spellings = {
        spelling
        for name in names
        for spelling in current_owner_agent_name_lookup_candidates(name, identity)
    }
    scanned = SourceEntries()
    _collect_entries_naming(scanned, tuple(spellings), sources, identity)
    collect_owner_namespace_entries(scanned, identity)
    # Reservations are stored nowhere else, and are carried over as in a rebuild.
    stored = (read_registry(registry_path()) or {"entries": {}})["entries"]
    existing = {name: stored[name] for name in spellings & stored.keys()}
    entries: dict[str, dict[str, Any]] = {}
    collect_planned_reservation_entries(entries, {"entries": existing}, identity)
    entries.update(scanned)
    collect_inflight_claim_entries(entries, {"entries": existing}, identity)
    for name, entry in existing.items():
        if name not in entries and _is_unwritten_claim(entry):
            entries[name] = entry
    return _named(names, entries, identity)


def stored_owners_of(names: Collection[str]) -> dict[str, dict[str, Any]]:
    """Return the stored entries of *names* whose owner still exists.

    Nothing is proven here: a name that is left out may be taken, and another
    owner may have joined. Only ask when a later proof covers the answer.
    """
    stored = read_registry(registry_path())
    if stored is None or stored.get("scan_version") != SCAN_VERSION:
        return {}
    owners = _named(names, stored["entries"], AgentIdentitySnapshot.current())
    return {
        name: entry for name, entry in owners.items() if not entry_owner_missing(entry)
    }


def without_gone_owners(
    entries: dict[str, dict[str, Any]],
    sources: NameSources,
    identity: AgentIdentitySnapshot,
) -> dict[str, dict[str, Any]] | None:
    """Return the *entries* of *sources* without the agents removed since the scan.

    This gives what a new scan would. An entry depends only on the sources that
    name it, so just the names of the removed agents are derived again. Returns
    ``None`` for a removed import, which can also hold a namespace.
    """
    gone = {name for name, entry in entries.items() if entry_owner_missing(entry)}
    if not gone:
        return entries
    if any(entries[name].get("origin") != REGISTRY_ORIGIN_LOCAL for name in gone):
        return None
    remaining = {name: entry for name, entry in entries.items() if name not in gone}
    # Any other name has had one owner only.
    shared = tuple(
        name
        for name in gone
        if entries[name].get("container_kind") is not None
        or entries[name].get("collision_owners")
    )
    if not shared:
        return remaining
    derived = SourceEntries()
    _collect_entries_naming(derived, shared, sources, identity, only_present=True)
    remaining.update((name, derived[name]) for name in shared if name in derived)
    return remaining


def _collect_entries_naming(
    entries: dict[str, dict[str, Any]],
    names: tuple[str, ...],
    sources: NameSources,
    identity: AgentIdentitySnapshot,
    *,
    only_present: bool = False,
) -> None:
    """Derive the entries of *names*, and maybe of others, as a rebuild does."""
    for source in sources.artifacts:
        if (_may_name(source.meta, names) or _may_name(source.done, names)) and not (
            only_present and not os.path.exists(source.path)
        ):
            add_artifact_entries(entries, source, sources.dismissed_suffixes, identity)
    for bundle in sources.bundles:
        if _may_name(bundle.payload, names) and not (
            only_present and not os.path.isfile(bundle.path)
        ):
            collect_single_bundle_entries(entries, bundle, identity)


def _may_name(payload: dict[str, Any] | None, names: tuple[str, ...]) -> bool:
    """Return whether *payload* could reserve one of *names*, or a prefix of it."""
    if payload is None:
        return False
    if any(payload.get(field) for field in PROVENANCE_FIELDS):
        return True  # an import reserves another spelling than it stores
    clan = clan_from_payload(payload)
    values = (
        payload.get("name"),
        payload.get("workflow_name"),
        payload.get("agent_name"),
        agent_session_from_payload(payload),
        None if clan is None else clan[0],
    )
    return any(isinstance(value, str) and value.startswith(names) for value in values)


def _is_unwritten_claim(entry: object) -> bool:
    """Return whether only the registry knows that a directory holds a name.

    An agent claims its name before it writes any metadata. Once the directory
    names an agent, that counts alone: it may be another one by now.
    """
    if (
        not isinstance(entry, dict)
        or entry.get("source") != "artifact"
        or entry.get("reservation_kind") in CARRIED_RESERVATION_KINDS
        or entry_owner_missing(entry)
    ):
        return False
    directory = Path(str(entry.get("artifacts_dir")))
    try:
        return not payload_has_identity(
            read_present_json_object(directory / "agent_meta.json"),
            read_present_json_object(directory / "done.json"),
        )
    except OSError:
        return True  # an owner that cannot be read cannot be disproved


def _named(
    names: Collection[str],
    entries: Mapping[str, Any],
    identity: AgentIdentitySnapshot,
) -> dict[str, dict[str, Any]]:
    """Select the entry of each name in the first spelling that is stored."""
    found: dict[str, dict[str, Any]] = {}
    for name in names:
        for spelling in current_owner_agent_name_lookup_candidates(name, identity):
            entry = entries.get(spelling)
            if isinstance(entry, dict):
                found[name] = entry
                break
    return found


__all__ = ["scanned_owners_of", "stored_owners_of", "without_gone_owners"]
