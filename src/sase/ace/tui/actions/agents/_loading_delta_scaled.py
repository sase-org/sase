"""Delta-scaled preparation for exact-artifact deltas.

Small ``artifact_delta`` loads currently pay full-corpus preparation when
the roster has ordinary sessions, clans, capacity, or a live capacity
report. This module uses the bounded affected-graph ownership primitive
to copy only the write set, then runs status, slot, and clan projections
on those detached rows while live unaffected rows stay read-only.

The scoped path only triggers for scalar-only deltas: every incoming row
matches a cached row by identity, the affected closure is eligible, no
new roots, no deletions, no dismissals, no repair, no bounded prefix, no
running-claims scans. Membership, order, dedup, identity, query, and
oversized-closure cases fall back to the full pipeline.

For eligible scalar deltas the global order, dedup, and reattach passes
are no-ops (their keys are all in the relationship set), so the scoped
path:

* owns only the affected closure via ``own_affected_apply_snapshot``,
* patches incoming scalars onto those detached rows,
* runs scoped status normalization on the closure,
* scopes tree projection to affected clans,
* builds capacity snapshots via O(N) reads and applies slot writes to
  detached rows, copy-on-write when an unrelated waiter/runner actually
  changes,
* runs fold filtering as a read-only selection,
* shares back only the closure (unaffected rows are already live).

Fallback preserves exactness: any uncertainty returns None and the caller
runs the full pipeline unchanged.
"""

from __future__ import annotations

import threading
from copy import copy
from dataclasses import fields
from typing import TYPE_CHECKING

from ...models._agent_graph import AGENT_RELINK_FIELDS, AffectedClosure
from ...models.agent import Agent
from ._loading_compute_merge import merge_clan_context
from ._loading_delta_dismissed import dismissed_lookup_for_snapshot
from ._loading_delta_slots import (
    apply_scoped_slot_context,
    delta_changes_capacity,
)

if TYPE_CHECKING:
    from collections.abc import Set as AbstractSet

    from ...models.agent import AgentType
    from ._loading_compute_types import PreparedApplySnapshot


_SCOPED_AFFECTED_LOCK = threading.Lock()
# Records the affected identities of the last scoped-path successes, keyed
# by ``id(request_snapshot)`` with the incoming identities stored alongside
# for validation. Lets the artifact-delta disk path patch the
# content-search index for only the affected rows instead of rebuilding it
# over the full roster. Bounded: only the most recent successes stay.
_SCOPED_AFFECTED: dict[int, tuple[tuple, frozenset]] = {}
_SCOPED_AFFECTED_MAX = 16


def _record_scoped_affected_identities(
    request_snapshot: object,
    incoming: list,
    affected_identities: frozenset,
) -> None:
    """Remember which identities the scoped path just rewrote."""
    incoming_identities = tuple(agent.identity for agent in incoming)
    with _SCOPED_AFFECTED_LOCK:
        _SCOPED_AFFECTED[id(request_snapshot)] = (
            incoming_identities,
            frozenset(affected_identities),
        )
        while len(_SCOPED_AFFECTED) > _SCOPED_AFFECTED_MAX:
            _SCOPED_AFFECTED.pop(next(iter(_SCOPED_AFFECTED)))


def scoped_affected_identities(
    request_snapshot: object,
    incoming: list,
) -> frozenset | None:
    """Return the scoped path's affected identities for *request_snapshot*.

    Returns None unless this exact snapshot object took the scoped path
    with these exact incoming rows, so a fallback (or a recycled object
    id) can never serve a stale patch set.
    """
    incoming_identities = tuple(agent.identity for agent in incoming)
    with _SCOPED_AFFECTED_LOCK:
        cached = _SCOPED_AFFECTED.get(id(request_snapshot))
    if cached is None or cached[0] != incoming_identities:
        return None
    return cached[1]


SCALAR_ONLY_MAX_INCOMING = 16
_SCALAR_ONLY_MIN_CACHED = 100


def _apply_incoming_scalars(owned: Agent, incoming: Agent) -> None:
    """Copy scalar fields from worker-owned *incoming* onto a detached row."""
    owned.clan_context = merge_clan_context(owned.clan_context, incoming.clan_context)
    skip = set(AGENT_RELINK_FIELDS)
    skip.add("clan_context")
    for field in fields(Agent):
        if field.name in skip:
            continue
        value = getattr(incoming, field.name)
        if isinstance(value, (list, dict, set)):
            value = copy(value)
        setattr(owned, field.name, value)


def _normalize_owned_closure(roster: list[Agent], closure: AffectedClosure) -> None:
    """Rebuild session presentation only on detached affected rows."""
    from ...models._agent_status_apply import apply_status_overrides

    owned = [agent for agent in roster if agent.identity in closure.affected_identities]
    if not owned:
        return
    top_level = [agent for agent in owned if not agent.parent_workflow]
    workflow_steps = [agent for agent in owned if agent.parent_workflow]
    apply_status_overrides(
        top_level,
        workflow_steps,
        classify_diff_badges=False,
    )


def _project_affected_clans(
    roster: list[Agent],
    closure: AffectedClosure,
) -> list[Agent]:
    """Project clan trees only for clans that intersect the write set."""
    from ...models._agent_tree import project_clan_tree

    by_identity = {agent.identity: agent for agent in roster}
    affected_clan_keys: set[tuple[str | None, str | None]] = set()
    for ident in closure.affected_identities:
        agent = by_identity.get(ident)
        if agent is None or not agent.agent_clan:
            continue
        affected_clan_keys.add((agent.agent_clan, agent.agent_clan_generation))
    if not affected_clan_keys:
        return roster

    def _in_affected_clan(agent: Agent) -> bool:
        return (agent.agent_clan, agent.agent_clan_generation) in affected_clan_keys

    first_idx = next(
        (index for index, agent in enumerate(roster) if _in_affected_clan(agent)),
        None,
    )
    if first_idx is None:
        return roster
    clan_rows = [agent for agent in roster if _in_affected_clan(agent)]
    projected = project_clan_tree(clan_rows)
    kept_before = [
        agent for agent in roster[:first_idx] if not _in_affected_clan(agent)
    ]
    kept_after = [agent for agent in roster[first_idx:] if not _in_affected_clan(agent)]
    return [*kept_before, *projected, *kept_after]


def _fold_filter(
    agents: list[Agent],
    snapshot: PreparedApplySnapshot,
) -> tuple[list[Agent], dict[str, tuple[int, int]]]:
    if snapshot.fold_levels is None:
        return list(agents), {}
    from ...models.fold_state import FoldLevel
    from ...models._fold_filter import filter_agents_by_fold_state

    class _FoldStateSnapshot:
        def __init__(self, levels: dict[str, FoldLevel]) -> None:
            self._levels = levels

        def get(self, key: str) -> FoldLevel:
            return self._levels.get(key, FoldLevel.COLLAPSED)

    return filter_agents_by_fold_state(
        agents,
        _FoldStateSnapshot(snapshot.fold_levels),  # type: ignore[arg-type]
    )


def try_scoped_worker_boundary(
    all_agents: list[Agent],
    dismissed_from_loader: list[Agent],
    dismissed_snapshot: set[tuple[AgentType, str, str | None]],
    hide_non_run_agents: bool,
    snapshot: PreparedApplySnapshot,
    *,
    dismissed_bundle_snapshot: AbstractSet[tuple[AgentType, str, str | None]]
    | None = None,
) -> object | None:
    """Attempt the delta-scaled worker boundary for mixed-roster scalars.

    Returns a ``PreparedApplyBoundary`` equivalent to the full pipeline for
    bounded scalar exact deltas, including ordinary sessions, clans, and a
    live capacity report. A non-None capacity report or an unrelated
    session elsewhere in the roster does not by itself force fallback.
    Membership, repair, query, removal, and oversized closures still use
    the full path.

    Dismissed state no longer forces fallback on its own: a cached
    dismissed-lookup index (identities and suffixes) is checked against
    only the bounded incoming rows, and the scoped path is taken unless
    an incoming row really is dismissed or recovered.
    """
    from ._loading_graph import (
        classify_exact_delta_fast_path,
        own_affected_apply_snapshot,
    )

    fleet_source_rows = snapshot.fleet_rows
    fast = classify_exact_delta_fast_path(snapshot)
    if not fast.eligible:
        return None
    if snapshot.explicit_removals is not None:
        from ._removal_tombstones import EMPTY_EXPLICIT_REMOVALS

        if snapshot.explicit_removals is not EMPTY_EXPLICIT_REMOVALS:
            try:
                if len(snapshot.explicit_removals) > 0:  # type: ignore[arg-type]
                    return None
            except Exception:
                return None
    load_state = snapshot.load_state
    deleted_dirs = set(
        getattr(load_state, "deleted_artifact_dirs", frozenset()) or frozenset()
        if load_state is not None
        else frozenset()
    )
    if deleted_dirs:
        return None

    incoming = list(all_agents)
    cached = list(snapshot.cached_agents_with_children)
    if not incoming or not cached:
        return None
    if len(incoming) > SCALAR_ONLY_MAX_INCOMING:
        return None
    if len(cached) < _SCALAR_ONLY_MIN_CACHED:
        return None

    # Dismissed-lookup gate: recoveries join the effective dismissed set
    # exactly as in ``compute_apply_loaded_agents``. Any recovery at all
    # forces fallback (it changes the recovery bookkeeping the scoped
    # ``PreparedApplyData`` would otherwise drop); otherwise only the
    # bounded incoming rows are checked, so an 80k-identity dismissed
    # snapshot of unrelated rows stays on the scoped path.
    recovered = {
        agent.identity
        for agent in dismissed_from_loader
        if getattr(agent, "_loaded_from_dismissed_bundle", False)
        and agent.identity not in (dismissed_snapshot or set())
    }
    if recovered:
        return None
    lookup = dismissed_lookup_for_snapshot(
        snapshot,
        dismissed_snapshot,
        dismissed_bundle_snapshot,
        recovered,
    )
    incoming_identities = {agent.identity for agent in incoming}
    for agent in incoming:
        if lookup.would_filter(agent):
            return None
    for agent in dismissed_from_loader:
        if agent.identity in incoming_identities:
            return None
    from ...models.agent_status import DISMISSABLE_STATUSES

    for agent in incoming:
        if (
            agent.hidden
            and agent.status in DISMISSABLE_STATUSES
            and agent.status != "FAILED"
        ):
            return None

    occupancy_changed = delta_changes_capacity(cached, incoming)
    request_snapshot = snapshot
    owned = own_affected_apply_snapshot(snapshot, incoming)
    if owned is None:
        return None
    snapshot, memo, closure = owned
    roster = list(snapshot.cached_agents_with_children)
    by_identity = {agent.identity: agent for agent in roster}
    for inc in incoming:
        owned_row = by_identity.get(inc.identity)
        if owned_row is None:
            return None
        _apply_incoming_scalars(owned_row, inc)

    _normalize_owned_closure(roster, closure)
    roster = _project_affected_clans(roster, closure)
    runner_capacity, roster, replacements = apply_scoped_slot_context(
        roster,
        closure,
        snapshot,
        memo,
        occupancy_changed=occupancy_changed,
    )

    if snapshot.proc_projection is not None:
        from ...models.agent_named_procs import (
            merge_named_proc_agents,
            named_proc_agents_from_observed,
        )

        named_procs = named_proc_agents_from_observed(
            snapshot.proc_projection.rows,
            dismissed_proc_ids=snapshot.dismissed_named_procs,
        )
        roster = merge_named_proc_agents(roster, named_procs)

    from sase.project_display_names import attach_project_display_names

    attach_project_display_names(
        [agent for agent in roster if agent.identity in closure.affected_identities]
    )

    from ._loading_helpers import is_always_visible

    always_visible = [agent for agent in roster if is_always_visible(agent)]
    hideable = [agent for agent in roster if not is_always_visible(agent)]
    if always_visible and bool(hide_non_run_agents) and hideable:
        filtered = always_visible
        hidden_count = len(hideable)
    else:
        filtered = list(roster)
        hidden_count = 0

    from ._loading_compute_types import PreparedApplyData

    capacity_agents = [
        replacements.get(id(agent), agent)
        for agent in snapshot.capacity_agents_with_children
    ] or list(filtered)
    from ...models._agent_graph import adopt_agents

    adopted_dismissed = (
        adopt_agents(list(dismissed_from_loader), memo) if dismissed_from_loader else []
    )
    prep = PreparedApplyData(
        filtered_agents=filtered,
        has_always_visible=bool(always_visible),
        hidden_count=hidden_count,
        hideable_agents=hideable,
        dismissed_agent_objects=adopted_dismissed,
        capacity_agents=capacity_agents,
    )

    visible, fold_counts = _fold_filter(filtered, snapshot)

    def _local_rows(rows: list[Agent]) -> list[Agent]:
        return [agent for agent in rows if not agent.fleet_origin_alias]

    from ._loading_compute import PreparedFoldFiltering
    from ._loading_compute_types import PreparedApplyBoundary

    copied = sum(
        1
        for live_row, owned_row in zip(
            cached, snapshot.cached_agents_with_children, strict=True
        )
        if live_row is not owned_row
    )
    from ...util.trace import tui_trace

    with tui_trace(
        "agents.delta_prep_scaled",
        incoming=len(incoming),
        cached=len(cached),
        closure=closure.closure_size,
        copied=copied,
        reason=closure.reason,
    ):
        pass

    _record_scoped_affected_identities(
        request_snapshot, incoming, closure.affected_identities
    )

    return PreparedApplyBoundary(
        prep=prep,
        fold=PreparedFoldFiltering(
            unfiltered_agents=list(filtered),
            visible_agents=visible,
            fold_counts=fold_counts,
            local_unfiltered_agents=list(filtered),
            local_visible_agents=_local_rows(visible),
        ),
        selection=snapshot.selection,
        runner_capacity=runner_capacity,
        runner_capacity_estimate=runner_capacity,
        capacity_generation=snapshot.capacity_generation,
        proc_generation=snapshot.proc_generation,
        fleet_source_rows=tuple(fleet_source_rows),
        dismissed_agents_snapshot=frozenset(snapshot.dismissed_agents),
        removal_generation=snapshot.removal_generation,
    )
