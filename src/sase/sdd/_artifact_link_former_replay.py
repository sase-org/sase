"""Find facts a renamed project already recorded under a former key.

Derived links and rename aliases get an operation id hashed from the project
key, so replaying one after a rename makes a new id for the same fact. Callers
check here first, and a fact the former project already stored, queued, or
parked is not recorded twice.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sase.sdd._artifact_link_outbox_parked import read_artifact_link_parked_entries
from sase.sdd._artifact_link_project_identity import (
    resolve_artifact_link_project_identity,
)


@dataclass(frozen=True, slots=True)
class _FormerOperationIndex:
    """Operation ids recorded under each former key."""

    former_keys: tuple[str, ...] = ()
    recorded: frozenset[tuple[str, str]] = frozenset()

    def holds(self, operation_id_for: Callable[[str], str]) -> bool:
        """Return whether any former key already recorded this fact.

        *operation_id_for* returns the fact's operation id under one key.
        """

        return any(
            (key, operation_id_for(key)) in self.recorded for key in self.former_keys
        )


def former_operation_index(store: Any) -> _FormerOperationIndex:
    """Index the former operations *store* can see, without cost when none exist."""

    identity = resolve_artifact_link_project_identity(
        str(store.project_key), store.sidecar_roots
    )
    former_keys = identity.shared_former_keys
    if not former_keys:
        return _FormerOperationIndex()
    snapshot = store.artifact_link_event_snapshot(include_pending=True, strict=False)
    recorded = {
        (str(candidate.event["project_key"]), str(candidate.event["operation_id"]))
        for candidate in snapshot.candidates
        if candidate.event["project_key"] in former_keys
    }
    recorded.update(
        (key, item.entry.id)
        for key in identity.local_former_keys
        for item in read_artifact_link_parked_entries(key)
    )
    return _FormerOperationIndex(former_keys, frozenset(recorded))


__all__ = ["former_operation_index"]
