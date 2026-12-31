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
from dataclasses import dataclass, fields
from typing import TYPE_CHECKING

from sase.agent.status_buckets import agent_status_bucket

from ...models._agent_graph import AGENT_RELINK_FIELDS, AffectedClosure
from ...models.agent import Agent
from ._loading_compute_merge import merge_clan_context

if TYPE_CHECKING:
    from collections.abc import Set as AbstractSet

    from ...models.agent import AgentType
    from ...models.agent_runner_slots import RunnerCapacitySnapshot
    from ._loading_compute_types import PreparedApplySnapshot


@dataclass(frozen=True)
class _DismissedLookupIndex:
    """Dismissed-lookup index for scalar exact deltas.

    Mirrors the dismissed filter in :func:`compute_apply_loaded_agents`
    (identity match, broad suffix match for non-RUNNING rows, and the
    narrower ``(cl_name, raw_suffix)`` match for non-live RUNNING rows).
    Identity checks run in O(1) against the live dismissed and bundle
    sets, so no per-snapshot copy is ever built; only the suffix sets
    (which need a full scan to derive) are cached, and that cache is
    keyed by cheap content validators so steady-state deltas reuse it
    instead of rescanning 80k identities per tick.

    Incoming rows (at most ``_SCALAR_ONLY_MAX_INCOMING``) are checked
    against the index instead of bailing on any nonempty dismissed
    bundle. Recovered-bundle identities are not folded in: any recovery
    at all forces the full pipeline (see ``try_scoped_worker_boundary``),
    because it changes the recovery bookkeeping the scoped
    ``PreparedApplyData`` would otherwise drop.
    """

    dismissed_snapshot: object = None
    dismissed_bundle_snapshot: object = None
    suffixes: frozenset[str] = frozenset()
    cl_suffixes: frozenset[tuple[str, str]] = frozenset()

    def _identity_dismissed(self, identity: object) -> bool:
        if self.dismissed_snapshot:
            try:
                if identity in self.dismissed_snapshot:  # type: ignore[operator]
                    return True
            except TypeError:
                pass
        if self.dismissed_bundle_snapshot:
            try:
                if identity in self.dismissed_bundle_snapshot:  # type: ignore[operator]
                    return True
            except TypeError:
                pass
        return False

    def would_filter(self, agent: Agent) -> bool:
        """Return whether the full pipeline would filter *agent* out."""
        if agent.runner_is_live:
            return False
        if self._identity_dismissed(agent.identity):
            return True
        if (
            agent.status != "RUNNING"
            and agent.raw_suffix is not None
            and agent.raw_suffix in self.suffixes
        ):
            return True
        if (
            agent.status == "RUNNING"
            and agent.raw_suffix is not None
            and (
                (agent.cl_name, agent.raw_suffix) in self.cl_suffixes
                or (agent.cl_name == "unknown" and agent.raw_suffix in self.suffixes)
            )
        ):
            return True
        return False


_DISMISSED_SUFFIX_CACHE_LOCK = threading.Lock()
# Suffix sets derived from the effective dismissed set, keyed by cheap
# O(1) content validators. Dismissed content only changes through the
# dismissed-agents writers (which move the on-disk signatures) or through
# in-memory add/remove flows (which move the length), so steady-state
# deltas reuse one entry instead of rescanning 80k identities per tick.
# A same-length in-memory swap with unchanged file signatures would reuse
# a stale entry for one delta; every dismissed mutation persists to disk,
# so the next delta rebuilds. Bounded: only the most recent states stay.
_DISMISSED_SUFFIX_CACHE: dict[
    tuple, tuple[frozenset[str], frozenset[tuple[str, str]]]
] = {}
_DISMISSED_SUFFIX_CACHE_MAX = 4


def _dismissed_content_key(
    dismissed_snapshot: set | frozenset | None,
    dismissed_bundle_snapshot: object | None,
) -> tuple:
    """Return O(1) validators for the current dismissed content."""
    try:
        dismissed_len = len(dismissed_snapshot) if dismissed_snapshot else 0
    except TypeError:
        dismissed_len = 0
    bundle_id = id(dismissed_bundle_snapshot)
    try:
        bundle_len = (
            len(dismissed_bundle_snapshot)  # type: ignore[arg-type]
            if dismissed_bundle_snapshot
            else 0
        )
    except TypeError:
        bundle_len = 0
    dismissed_sig: object = None
    bundle_sig: object = None
    try:
        from sase.ace.dismissed_agents import (
            dismissed_agents_file_signature,
            dismissed_bundle_index_signature,
        )

        dismissed_sig = dismissed_agents_file_signature()
        bundle_sig = dismissed_bundle_index_signature()
    except Exception:
        pass
    return (bundle_id, bundle_len, dismissed_len, dismissed_sig, bundle_sig)


def _cached_dismissed_suffixes(
    dismissed_snapshot: set | frozenset | None,
    dismissed_bundle_snapshot: object | None,
) -> tuple[frozenset[str], frozenset[tuple[str, str]]]:
    """Return cached (suffixes, cl_suffixes) for the dismissed content."""
    key = _dismissed_content_key(dismissed_snapshot, dismissed_bundle_snapshot)
    with _DISMISSED_SUFFIX_CACHE_LOCK:
        cached = _DISMISSED_SUFFIX_CACHE.get(key)
    if cached is not None:
        return cached
    suffixes: set[str] = set()
    cl_suffixes: set[tuple[str, str]] = set()
    for source in (dismissed_snapshot, dismissed_bundle_snapshot):
        if not source:
            continue
        try:
            identities = list(source)  # type: ignore[call-overload]
        except TypeError:
            continue
        for _, cl_name, raw_suffix in identities:
            if raw_suffix is None:
                continue
            suffixes.add(raw_suffix)
            cl_suffixes.add((cl_name, raw_suffix))
    entry = (frozenset(suffixes), frozenset(cl_suffixes))
    with _DISMISSED_SUFFIX_CACHE_LOCK:
        _DISMISSED_SUFFIX_CACHE[key] = entry
        while len(_DISMISSED_SUFFIX_CACHE) > _DISMISSED_SUFFIX_CACHE_MAX:
            _DISMISSED_SUFFIX_CACHE.pop(next(iter(_DISMISSED_SUFFIX_CACHE)))
    return entry


def _dismissed_lookup_for_snapshot(
    snapshot: object,
    dismissed_snapshot: set | frozenset | None,
    dismissed_bundle_snapshot: object | None,
    recovered: set,
) -> _DismissedLookupIndex:
    """Return the dismissed-lookup index for one snapshot.

    Identity checks always run against the live input sets; the suffix
    sets come from the cross-delta cache, so building the index is O(1)
    in steady state no matter how large the dismissed snapshot is. The
    *snapshot* argument keys nothing today — it documents which snapshot
    the check belongs to — and *recovered* must be empty (recoveries take
    the full pipeline before this is called).
    """
    del snapshot, recovered
    suffixes, cl_suffixes = _cached_dismissed_suffixes(
        dismissed_snapshot, dismissed_bundle_snapshot
    )
    return _DismissedLookupIndex(
        dismissed_snapshot=dismissed_snapshot,
        dismissed_bundle_snapshot=dismissed_bundle_snapshot,
        suffixes=suffixes,
        cl_suffixes=cl_suffixes,
    )


_SCOPED_AFFECTED_LOCK = threading.Lock()
# Records the affected identities of the last scoped-path successes, keyed
# by ``id(request_snapshot)`` with the incoming identities stored alongside
# for validation. Lets the artifact-delta disk path patch the
# content-search index for only the affected rows instead of rebuilding it
# over the full roster. Bounded like the lookup cache above.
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


_SCALAR_ONLY_MAX_INCOMING = 16
_SCALAR_ONLY_MIN_CACHED = 100
_SLOT_BUCKETS = frozenset({"Queued", "Running", "Starting", "Waiting"})
_CHARGED_STATES = frozenset({"holding", "riding_claim", "waiting"})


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


def _slot_signature(agent: Agent) -> tuple[object, ...]:
    return (
        agent.status,
        agent.runner_slots_in_use,
        agent.runner_slot_queue_position,
        agent.runner_slot_queue_size,
        agent.runner_occupied_capacity,
        agent.runner_effective_limit,
        agent.runner_admission_limit,
        agent.runner_capacity_blockers,
        agent.runner_capacity_shortfall,
        agent.runner_eligible,
        agent.capacity_state,
        agent.capacity_charged,
        agent.capacity_weight_source,
        agent.capacity_reason,
        agent.capacity_claim_owner_key,
        agent.capacity_claim_holder_dir,
        agent.capacity_claim_holder_name,
        agent.capacity_accounting_available,
    )


def _slot_write_candidate(agent: Agent) -> bool:
    if agent.slot_requested_at or agent.runner_is_live or agent.is_clan_container:
        return True
    # A session can mirror a monitor's own label, such as TESTING, and a row that
    # just stopped can still show its old charge.
    return (
        agent.capacity_state in _CHARGED_STATES
        or agent_status_bucket(agent) in _SLOT_BUCKETS
    )


def _capacity_inputs(agent: Agent) -> tuple[object, ...]:
    """Return the row fields that admission reads besides liveness and status."""
    return (
        agent.queue_weight,
        agent.queue_weight_explicit,
        agent.queue_weight_invalid,
        agent.queue_capacity,
        agent.queue_capacity_explicit,
        agent.queue_capacity_multiplier,
        agent.wait_runners,
        agent.wait_runners_explicit,
        agent.wait_priority,
        agent.runner_slot_yielded,
        agent.runner_claim_owner_key,
        agent.monitor_state,
        agent.gate_state,
        agent.stop_time,
    )


def _delta_changes_capacity(
    roster: list[Agent],
    incoming: list[Agent],
) -> bool:
    by_identity = {agent.identity: agent for agent in roster}
    for inc in incoming:
        live = by_identity.get(inc.identity)
        if live is None:
            return True
        if bool(live.runner_is_live) != bool(inc.runner_is_live):
            return True
        if live.pid != inc.pid or live.slot_requested_at != inc.slot_requested_at:
            return True
        if _capacity_inputs(live) != _capacity_inputs(inc):
            return True
        try:
            if agent_status_bucket(live) != agent_status_bucket(inc):
                return True
        except Exception:
            if live.status != inc.status:
                return True
    return False


def _apply_scoped_slot_context(
    roster: list[Agent],
    closure: AffectedClosure,
    snapshot: PreparedApplySnapshot,
    memo: dict[int, Agent],
    *,
    occupancy_changed: bool,
) -> tuple[RunnerCapacitySnapshot, list[Agent], dict[int, Agent]]:
    """Apply slot writes to detached rows; copy-on-write changed waiters.

    The last value maps each live row's ``id`` to the copy that replaces it, so the
    caller can swap it in every other roster too.
    """
    from sase.config.core import get_max_running_agents
    from sase.core.agent_hold_facade import active_agent_hold_records

    from ...models._agent_graph import copy_agent_rows_delta_isolated
    from ...models.agent_runner_slots import refresh_runner_slot_context

    owned_rows = [
        agent for agent in roster if agent.identity in closure.affected_identities
    ]
    extras: list[Agent] = []
    if occupancy_changed:
        extras = [
            agent
            for agent in roster
            if agent.identity not in closure.affected_identities
            and _slot_write_candidate(agent)
        ]
    extra_copies = copy_agent_rows_delta_isolated(extras, memo) if extras else []
    original_signatures = {extra.identity: _slot_signature(extra) for extra in extras}
    write_targets = [*owned_rows, *extra_copies]
    report = snapshot.capacity_report
    try:
        active_holds = tuple(active_agent_hold_records())
    except Exception:
        active_holds = ()
    if report is None:
        runner_capacity = refresh_runner_slot_context(
            write_targets,
            effective_limit=float(get_max_running_agents()),
            capacity_agents=roster,
            active_holds=active_holds,
        )
    else:
        runner_capacity = refresh_runner_slot_context(
            write_targets,
            capacity_agents=roster,
            raw_snapshot=report.raw_snapshot,
            report=report,
        )
    changed = {
        id(extra): copy_row
        for extra, copy_row in zip(extras, extra_copies, strict=True)
        if _slot_signature(copy_row) != original_signatures[extra.identity]
    }
    replacements = _replacements_with_linked_rows(
        roster,
        closure,
        changed,
        memo,
        spare=dict(zip(map(id, extras), extra_copies, strict=False)),
    )
    if replacements:
        roster = [replacements.get(id(agent), agent) for agent in roster]
    _relink_owned_rows(
        [*owned_rows, *replacements.values()],
        extras=extras,
        extra_copies=extra_copies,
        replacements=replacements,
    )
    return runner_capacity, roster, replacements


def _linked_rows(agent: Agent) -> list[Agent]:
    """Return every row that *agent* refers to."""
    linked: list[Agent] = []
    for name in AGENT_RELINK_FIELDS:
        value = getattr(agent, name)
        if isinstance(value, Agent):
            linked.append(value)
        elif isinstance(value, list):
            linked.extend(item for item in value if isinstance(item, Agent))
    return linked


def _replacements_with_linked_rows(
    roster: list[Agent],
    closure: AffectedClosure,
    changed: dict[int, Agent],
    memo: dict[int, Agent],
    *,
    spare: dict[int, Agent],
) -> dict[int, Agent]:
    """Extend *changed* with every live row that refers to a replaced one.

    A session reads its queued turn through a link. If only the turn is replaced,
    the session goes on showing the old turn, so it needs a copy as well.
    """
    if not changed:
        return {}
    from ...models._agent_graph import copy_agent_rows_delta_isolated

    referrers: dict[int, list[Agent]] = {}
    for agent in roster:
        if agent.identity not in closure.affected_identities:
            for target in _linked_rows(agent):
                referrers.setdefault(id(target), []).append(agent)
    replacements = dict(changed)
    pending = list(changed)
    while pending:
        for agent in referrers.get(pending.pop(), ()):
            if id(agent) in replacements:
                continue
            copy_row = spare.get(id(agent))
            if copy_row is None:
                (copy_row,) = copy_agent_rows_delta_isolated([agent], memo)
            replacements[id(agent)] = copy_row
            pending.append(id(agent))
    return replacements


def _relink_owned_rows(
    owned: list[Agent],
    *,
    extras: list[Agent],
    extra_copies: list[Agent],
    replacements: dict[int, Agent],
) -> None:
    """Point worker-owned rows at the rows the new roster keeps.

    They were copied before it was known which other rows change, so they can still
    refer to a replaced live row, or to the unused copy of an unchanged one.
    """
    table = dict(replacements)
    for extra, copy_row in zip(extras, extra_copies, strict=True):
        if id(extra) not in replacements:
            table[id(copy_row)] = extra
    if not table:
        return
    for agent in owned:
        for name in AGENT_RELINK_FIELDS:
            value = getattr(agent, name)
            if isinstance(value, Agent):
                if id(value) in table:
                    setattr(agent, name, table[id(value)])
            elif isinstance(value, list) and any(id(item) in table for item in value):
                setattr(agent, name, [table.get(id(item), item) for item in value])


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
    if len(incoming) > _SCALAR_ONLY_MAX_INCOMING:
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
    lookup = _dismissed_lookup_for_snapshot(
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

    occupancy_changed = _delta_changes_capacity(cached, incoming)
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
    runner_capacity, roster, replacements = _apply_scoped_slot_context(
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
