"""Owner discovery and target classification for bead-work cleanup.

This module is the import surface; the implementation lives in focused
siblings:

- :mod:`sase.bead._cli_work_cleanup_targets_views` — the agent-artifact and
  registry lookups that owners are classified against
- :mod:`sase.bead._cli_work_cleanup_targets_record` — one artifact record or
  stale registry entry
- :mod:`sase.bead._cli_work_cleanup_targets_slot` — every owner behind one slot,
  including session and clan containers
- :mod:`sase.bead._cli_work_cleanup_targets_task` — owners that ran the same task
  as one worker when it now launches as a swarm, or the reverse
- :mod:`sase.bead._cli_work_cleanup_stored` — the dismissed copies that go with a
  replaced name
- :mod:`sase.bead._cli_work_task_proof` — the proof that a task launch needs
  before it replaces anything

Callers import from here, so patch the names here to intercept them. To
intercept a call one sibling makes to another, patch the calling sibling.
"""

from __future__ import annotations

from sase.bead._cli_work_cleanup_targets_record import (
    classify_artifact_record,
    classify_stale_registry_owner,
)
from sase.bead._cli_work_cleanup_targets_slot import classify_slot_owner
from sase.bead._cli_work_cleanup_targets_task import (
    clan_stays_populated,
    classify_former_assignee,
    classify_task_slot_owner,
    former_assignee_is_proven,
    fresh_owned_target,
    mark_other_form,
    other_running_targets,
)
from sase.bead._cli_work_cleanup_stored import with_stored_copies
from sase.bead._cli_work_task_ownership import (
    is_task_clan_generation,
    ownership_evidence,
    targeted_task_ownership,
)
from sase.bead._cli_work_task_proof import (
    ownership_facts,
    running_retry_target,
    unproven_slot_owner,
    with_linked_turns,
    with_ownership_evidence,
)
from sase.bead._cli_work_cleanup_targets_views import (
    OwnerRecordLookup,
    TargetedOwnerLookup,
    load_agent_owner_view,
    lookup_registry_entry_without_rebuild,
)

__all__ = [
    "OwnerRecordLookup",
    "TargetedOwnerLookup",
    "clan_stays_populated",
    "classify_artifact_record",
    "classify_former_assignee",
    "classify_slot_owner",
    "classify_stale_registry_owner",
    "classify_task_slot_owner",
    "former_assignee_is_proven",
    "fresh_owned_target",
    "is_task_clan_generation",
    "load_agent_owner_view",
    "lookup_registry_entry_without_rebuild",
    "mark_other_form",
    "other_running_targets",
    "ownership_evidence",
    "ownership_facts",
    "running_retry_target",
    "targeted_task_ownership",
    "unproven_slot_owner",
    "with_linked_turns",
    "with_ownership_evidence",
    "with_stored_copies",
]
