"""Attach what each Agents row is charged now, and sum it onto containers."""

from __future__ import annotations

from typing import Any

from ._agent_runner_slot_capacity import (
    capacity_artifact_dir,
    finite_float,
    text_value,
)
from .agent import Agent


def accounting_index(
    raw_snapshot: dict[str, Any],
) -> tuple[dict[str, dict[str, Any]], bool]:
    """Index the snapshot's per-record accounting rows by artifact dir."""
    raw_accounting = raw_snapshot.get("accounting")
    if not isinstance(raw_accounting, list):
        return {}, False
    indexed: dict[str, dict[str, Any]] = {}
    for entry in raw_accounting:
        if not isinstance(entry, dict):
            continue
        artifact_dir = text_value(entry.get("artifact_dir"))
        if artifact_dir is not None and artifact_dir not in indexed:
            indexed[artifact_dir] = entry
    return indexed, True


def clear_capacity_accounting(agent: Agent) -> None:
    """Reset capacity display fields when no accounting can apply."""
    agent.capacity_state = None
    agent.capacity_charged = None
    agent.capacity_weight_source = None
    agent.capacity_reason = None
    agent.capacity_claim_owner_key = None
    agent.capacity_claim_holder_dir = None
    agent.capacity_claim_holder_name = None
    agent.capacity_accounting_available = None


def _capacity_holder_display_name(
    holder_dir: str | None,
    own_dir: str,
    source_agents: dict[str, Agent],
) -> str | None:
    """Resolve the holding member's display name for a riding-claim entry."""
    if holder_dir is None or holder_dir == own_dir:
        return None
    holder = source_agents.get(holder_dir)
    if holder is not None:
        label = holder.presented_agent_name or holder.agent_name or holder.cl_name
        if label:
            return label
    return holder_dir.rsplit("/", 1)[-1] or holder_dir


def attach_capacity_accounting(
    agent: Agent,
    entry: dict[str, Any] | None,
    *,
    available: bool,
    source_agents: dict[str, Agent],
) -> None:
    """Attach one accounting entry to its agent row.

    Workflow-step rows share their agent's artifact dir, so they are skipped
    explicitly: the mark belongs to the agent row, never the step row. Named
    procs never hold runner capacity and carry no mark either.
    """
    if agent.is_workflow_step_child or agent.is_named_proc:
        clear_capacity_accounting(agent)
        return
    agent.capacity_accounting_available = available
    if entry is None:
        agent.capacity_state = "unknown"
        agent.capacity_charged = None
        agent.capacity_weight_source = None
        agent.capacity_reason = "unavailable" if not available else "no_entry"
        agent.capacity_claim_owner_key = None
        agent.capacity_claim_holder_dir = None
        agent.capacity_claim_holder_name = None
        return
    own_dir = capacity_artifact_dir(agent)
    holder_dir = text_value(entry.get("claim_holder_artifact_dir"))
    agent.capacity_state = text_value(entry.get("state")) or "unknown"
    agent.capacity_charged = finite_float(entry.get("charged_weight"))
    agent.capacity_weight_source = text_value(entry.get("weight_source"))
    agent.capacity_reason = text_value(entry.get("reason_code"))
    agent.capacity_claim_owner_key = text_value(entry.get("claim_owner_key"))
    agent.capacity_claim_holder_dir = holder_dir
    agent.capacity_claim_holder_name = _capacity_holder_display_name(
        holder_dir, own_dir, source_agents
    )


def apply_clan_capacity_aggregates(
    agents: list[Agent],
    *,
    available: bool,
) -> None:
    """Sum member claims onto each clan container row.

    A container's mark sums ``charged_weight`` over its members' distinct
    ``claim_owner_key`` values, so serial riders sharing one claim count once
    and the visible container marks sum to the chip total. Monitors and gates
    hold capacity too, so membership here is every same-clan agent row, not
    the countable-node subset behind the R/W/D chip.
    """
    for container in agents:
        if not container.is_clan_container:
            continue
        key = (container.agent_clan, container.agent_clan_generation)
        reference = container.presented_clan_reference_name()
        holding: dict[str, float] = {}
        unknown = False
        members = 0
        for member in agents:
            if (
                member.is_clan_container
                or member.is_workflow_step_child
                or member.is_named_proc
            ):
                continue
            if (member.agent_clan, member.agent_clan_generation) != key:
                continue
            if member.presented_clan_reference_name() != reference:
                continue
            members += 1
            if member.capacity_state == "holding":
                owner = member.capacity_claim_owner_key or capacity_artifact_dir(member)
                charged = member.capacity_charged or 0.0
                _add_claim(holding, owner, charged)
            elif member.capacity_state not in (
                "riding_claim",
                "waiting",
                "not_holding",
            ):
                unknown = True
        container.capacity_accounting_available = available
        container.capacity_weight_source = None
        container.capacity_reason = None
        container.capacity_claim_owner_key = None
        container.capacity_claim_holder_dir = None
        container.capacity_claim_holder_name = None
        if holding:
            container.capacity_state = "holding"
            container.capacity_charged = sum(holding.values())
        elif members and not unknown:
            container.capacity_state = "not_holding"
            container.capacity_charged = 0.0
        else:
            container.capacity_state = "unknown"
            container.capacity_charged = None
            container.capacity_reason = "unavailable" if not available else "no_entry"


def _add_claim(claims: dict[str, float], owner: str, charged: float) -> None:
    """Count one claim at its highest charge, however many rows share it."""
    claims[owner] = max(claims.get(owner, 0.0), charged)


def apply_session_capacity_charges(
    agents: list[Agent],
    accounting: dict[str, dict[str, Any]],
    *,
    available: bool,
    source_agents: dict[str, Agent],
) -> None:
    """Give each sequential session container the charge of its turns.

    A container has its first turn's artifact directory, which says nothing once a
    later turn holds the units. Every turn is read from *accounting* by directory,
    never from its row, so a charge written here cannot count as its own claim.
    Parallel members are separate claims that the clan counts.
    """
    from .agent_session_members import (
        concrete_agent_session_turn_rows,
        current_agent_session_turn_row,
        is_sequential_agent_session_container,
    )

    for container in agents:
        if (
            container.is_clan_container
            or container.is_workflow_step_child
            or container.is_named_proc
            or not (container.runtime_children or container.followup_agents)
            or not is_sequential_agent_session_container(container)
        ):
            continue
        turns: dict[str, tuple[Agent, dict[str, Any]]] = {}
        for turn in (container, *concrete_agent_session_turn_rows(container)):
            artifact_dir = capacity_artifact_dir(turn)
            entry = accounting.get(artifact_dir)
            if entry is not None:
                turns.setdefault(artifact_dir, (turn, entry))

        claims: dict[str, float] = {}
        holders: list[Agent] = []
        for artifact_dir, (turn, entry) in turns.items():
            if entry.get("state") != "holding":
                continue
            owner = text_value(entry.get("claim_owner_key")) or artifact_dir
            _add_claim(claims, owner, finite_float(entry.get("charged_weight")) or 0.0)
            holders.append(turn)

        source: Agent | None
        if holders:
            source = holders[0]
        else:
            source = _idle_session_charge_source(
                turns, queued=container.wait_display_source
            ) or current_agent_session_turn_row(container)
        if source is None:
            continue
        attach_capacity_accounting(
            container,
            accounting.get(capacity_artifact_dir(source)),
            available=available,
            source_agents=source_agents,
        )
        if len(claims) > 1:
            container.capacity_charged = sum(claims.values())
            container.capacity_weight_source = None
            container.capacity_reason = None
            container.capacity_claim_owner_key = None


def _idle_session_charge_source(
    turns: dict[str, tuple[Agent, dict[str, Any]]],
    *,
    queued: Agent | None,
) -> Agent | None:
    """Return the turn that best explains why a session holds no claim itself."""
    if queued is not None:
        found = turns.get(capacity_artifact_dir(queued))
        if found is not None and found[1].get("state") == "waiting":
            return found[0]
    for turn, entry in turns.values():
        if entry.get("state") == "riding_claim":
            return turn
    for turn, entry in turns.values():
        if entry.get("state") == "not_holding" and entry.get("reason_code") in {
            "pending_question",
            "pending_gate",
        }:
            return turn
    return None
