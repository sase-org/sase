"""Scoped runner-slot projection for delta-scaled artifact deltas.

Decides whether a delta can move runner capacity, and applies the resulting
slot writes to detached rows, copy-on-write when an unrelated row changes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sase.agent.status_buckets import agent_status_bucket

from ...models._agent_graph import AGENT_RELINK_FIELDS, AffectedClosure
from ...models.agent import Agent

if TYPE_CHECKING:
    from ...models.agent_runner_slots import RunnerCapacitySnapshot
    from ._loading_compute_types import PreparedApplySnapshot

_SLOT_BUCKETS = frozenset({"Queued", "Running", "Starting", "Waiting"})
_CHARGED_STATES = frozenset({"holding", "riding_claim", "waiting"})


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
        agent.urgency_view,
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
    """Return the row fields that admission reads besides liveness and status.

    A value from an urgency level counts as that level. A live row shows what the
    level gives now, and a loaded one what its last check saved.
    """
    return (
        agent.queue_weight,
        agent.queue_weight_explicit,
        agent.queue_weight_invalid,
        *(
            (
                agent.queue_capacity,
                agent.queue_capacity_explicit,
                agent.queue_capacity_multiplier,
                agent.queue_capacity_role,
                agent.wait_runners,
                agent.wait_runners_explicit,
            )
            if agent.queue_capacity_urgency is None
            else ("urgency", agent.queue_capacity_urgency)
        ),
        agent.wait_priority if agent.wait_priority_urgency is None else None,
        agent.wait_priority_urgency,
        agent.urgency_level,
        agent.runner_slot_yielded,
        agent.runner_claim_owner_key,
        agent.monitor_state,
        agent.gate_state,
        agent.stop_time,
    )


def delta_changes_capacity(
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


def apply_scoped_slot_context(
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
