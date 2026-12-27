"""Owner discovery and target classification for bead-work cleanup.

This module is the import surface; the implementation lives in focused
siblings:

- :mod:`sase.bead._cli_work_cleanup_targets_views` — the agent-artifact and
  registry lookups that owners are classified against
- :mod:`sase.bead._cli_work_cleanup_targets_record` — one artifact record or
  stale registry entry
- :mod:`sase.bead._cli_work_cleanup_targets_slot` — every owner behind one slot,
  including session and clan containers

Callers import from here, so patch the names here to intercept them. To
intercept a call one sibling makes to another, patch the calling sibling.
"""

from __future__ import annotations

from sase.bead._cli_work_cleanup_targets_record import (
    classify_artifact_record,
    classify_stale_registry_owner,
)
from sase.bead._cli_work_cleanup_targets_slot import classify_slot_owner
from sase.bead._cli_work_cleanup_targets_views import (
    OwnerRecordLookup,
    TargetedOwnerLookup,
    load_agent_owner_view,
    lookup_registry_entry_without_rebuild,
)

__all__ = [
    "OwnerRecordLookup",
    "TargetedOwnerLookup",
    "classify_artifact_record",
    "classify_slot_owner",
    "classify_stale_registry_owner",
    "load_agent_owner_view",
    "lookup_registry_entry_without_rebuild",
]
