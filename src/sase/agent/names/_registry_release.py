"""Which stored reservations a finished wipe may take out of the registry.

A rebuild carries planned reservations over from the previous registry file. A
wipe has to drop the ones of the owners it removed, and nothing else: another
launch can take the same name while the wipe is still running.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sase.agent.names._registry_entries import CARRIED_RESERVATION_KINDS
from sase.core.agent_identity_facade import (
    AgentIdentitySnapshot,
    current_owner_agent_name_lookup_candidates,
)

# Together these tell one reservation from a later one for the same name.
_RESERVATION_FIELDS = (
    "artifacts_dir",
    "bundle_path",
    "raw_suffix",
    "reservation_kind",
    "container_kind",
    "clan_generation",
    "cleanup_token",
    "reserved_at",
)


@dataclass(frozen=True)
class NameRelease:
    """The names a wipe frees and the owners that it found there."""

    names: frozenset[str]
    artifact_dirs: frozenset[Path]
    """The resolved directories of the owners that the wipe removed."""

    expected_owners: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    """The registry entries of the requested names when the wipe was planned."""

    def drop_carried(
        self, carried: dict[str, dict[str, Any]], identity: AgentIdentitySnapshot
    ) -> None:
        """Remove the wiped owners' reservations from *carried*."""
        for name in self.names:
            for spelling in current_owner_agent_name_lookup_candidates(name, identity):
                entry = carried.get(spelling)
                if entry is not None and self._is_wiped(name, entry):
                    del carried[spelling]

    def free_stored(
        self, entries: Mapping[str, Any], identity: AgentIdentitySnapshot
    ) -> dict[str, Any] | None:
        """Return the *entries* of a current registry without the wiped owners' ones.

        A current registry holds no owner whose files are gone. Only reservations
        that no file backs can be left of them. Returns ``None`` if there are none.
        """
        carried = {
            name: entry
            for name, entry in entries.items()
            if entry.get("reservation_kind") in CARRIED_RESERVATION_KINDS
        }
        kept = dict(carried)
        self.drop_carried(kept, identity)
        freed = carried.keys() - kept.keys()
        if not freed:
            return None
        return {name: entry for name, entry in entries.items() if name not in freed}

    def _is_wiped(self, name: str, entry: Mapping[str, Any]) -> bool:
        directory = _owner_dir(entry)
        if directory is not None:
            return directory in self.artifact_dirs
        expected = self.expected_owners.get(name)
        return expected is not None and all(
            entry.get(key) == expected.get(key) for key in _RESERVATION_FIELDS
        )


def remaining_owner(
    name: str, entries: Mapping[str, Any], identity: AgentIdentitySnapshot
) -> dict[str, Any] | None:
    """Return the entry that still reserves *name* in any equivalent spelling."""
    for spelling in current_owner_agent_name_lookup_candidates(name, identity):
        entry = entries.get(spelling)
        if isinstance(entry, dict):
            return entry
    return None


def has_new_owner(entry: Mapping[str, Any], known_dirs: Collection[Path]) -> bool:
    """Return whether an agent outside *known_dirs* owns *entry*.

    *known_dirs* are the agents that existed when the wipe was planned. A
    bundle is only the record of an agent that has ended, never a new one.
    """
    return any(
        directory not in known_dirs
        for owner in _owners(entry)
        if owner.get("source") == "artifact"
        and (directory := _owner_dir(owner)) is not None
    )


def _owners(entry: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    yield entry
    collision_owners = entry.get("collision_owners")
    if isinstance(collision_owners, list):
        yield from (owner for owner in collision_owners if isinstance(owner, dict))


def _owner_dir(entry: Mapping[str, Any]) -> Path | None:
    value = entry.get("artifacts_dir")
    if not isinstance(value, str) or not value:
        return None
    return Path(value).expanduser().resolve(strict=False)


__all__ = ["NameRelease", "has_new_owner", "remaining_owner"]
