"""Read-only projections over the durable agent-name registry."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from sase.agent.names._registry_entries import is_agent_session_container_kind
from sase.agent.names._registry_sources import NameSourcesIncompleteError
from sase.core.agent_identity_facade import (
    AgentIdentitySnapshot,
    current_owner_agent_name_key,
    current_owner_agent_name_lookup_candidates,
    present_agent_name,
)

RegistryLoader = Callable[[], dict[str, Any]]


def lookup_registered_name(
    name: str, *, load_registry: RegistryLoader
) -> dict[str, Any] | None:
    """Return registry owner metadata for *name*, if reserved."""
    identity = AgentIdentitySnapshot.current()
    candidates = current_owner_agent_name_lookup_candidates(name, identity)
    entries = _entries_for(candidates, load_registry)
    for candidate in candidates:
        entry = entries.get(candidate)
        if isinstance(entry, dict):
            return dict(entry)
    return None


def is_name_reserved(name: str, *, load_registry: RegistryLoader) -> bool:
    """Return whether *name* is reserved by an existing agent."""
    identity = AgentIdentitySnapshot.current()
    candidates = current_owner_agent_name_lookup_candidates(name, identity)
    entries = _entries_for(candidates, load_registry)
    return any(candidate in entries for candidate in candidates)


def _entries_for(
    candidates: Sequence[str], load_registry: RegistryLoader
) -> dict[str, Any]:
    """Load the entries, accepting an incomplete scan for a name known as taken."""
    try:
        return load_registry()["entries"]
    except NameSourcesIncompleteError as exc:
        if any(candidate in exc.known_entries for candidate in candidates):
            return exc.known_entries
        raise


def get_reserved_agent_names(*, load_registry: RegistryLoader) -> set[str]:
    """Return every name currently reserved by the registry."""
    return set(load_registry()["entries"])


def get_blocked_local_namespace_roots(
    *, load_registry: RegistryLoader
) -> dict[str, dict[str, Any]]:
    """Return ``{root_name: entry}`` for entries that block local allocation.

    Mirrors the guard in ``ensure_local_namespace_available``: an entry whose
    ``container_kind`` is ``owner_namespace`` or whose ``origin`` is an
    import origin blocks every local name at or beneath its dotted prefix.
    """
    blocked: dict[str, dict[str, Any]] = {}
    for name, entry in load_registry()["entries"].items():
        if not isinstance(entry, dict):
            continue
        if entry.get("container_kind") == "owner_namespace" or entry.get("origin") in {
            "import_v1",
            "import_v2",
        }:
            blocked[name] = entry
    return blocked


def get_reserved_clan_names(*, load_registry: RegistryLoader) -> set[str]:
    """Return every name owned by a clan container."""
    return {
        name
        for name, entry in load_registry()["entries"].items()
        if isinstance(entry, dict) and entry.get("container_kind") == "clan"
    }


def get_reserved_agent_session_names(*, load_registry: RegistryLoader) -> set[str]:
    """Return every name owned by a sequential agent-session container."""
    return {
        name
        for name, entry in load_registry()["entries"].items()
        if isinstance(entry, dict)
        and is_agent_session_container_kind(entry.get("container_kind"))
    }


def get_reserved_agent_name_map(*, load_registry: RegistryLoader) -> dict[str, str]:
    """Return ``{name: owner_path}`` for names with a known owner path."""
    out: dict[str, str] = {}
    for name, entry in load_registry()["entries"].items():
        if not isinstance(entry, dict):
            continue
        owner_path = entry.get("artifacts_dir") or entry.get("bundle_path")
        if isinstance(owner_path, str) and owner_path:
            out[name] = owner_path
    return out


def lowest_name_suggestion(base: str, *, load_registry: RegistryLoader) -> str:
    """Return the lowest available ``<base><N>`` suggestion."""
    identity = AgentIdentitySnapshot.current()
    visible_base = present_agent_name(base, identity)
    reserved = {
        current_owner_agent_name_key(name, identity)
        for name in get_reserved_agent_names(load_registry=load_registry)
    }
    n = 1
    while True:
        candidate = f"{visible_base}{n}"
        if current_owner_agent_name_key(candidate, identity) not in reserved:
            return candidate
        n += 1
