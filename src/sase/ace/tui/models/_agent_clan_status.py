"""Status projection for rootless agent-clan containers."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from sase.agent.status_buckets import (
    QUEUED_STATUS_BUCKET,
    aggregate_agent_group_effective_status,
    aggregate_agent_group_status,
    agent_status_bucket,
    clan_status_source_index,
    status_bucket_for_values,
)

from .agent_time import wait_display_agent

if TYPE_CHECKING:
    from .agent import Agent
    from .agent_types import AgentType

_CLAN_MEMBER_STATUS_PRIORITIES: dict[str, int] = {
    "Failed": 0,
    "Stopped": 1,
    "Running": 2,
    "Starting": 2,
    QUEUED_STATUS_BUCKET: 3,
    "Waiting": 4,
    "Done": 5,
}

_TURN_STATUS_PRESENTATION_FIELDS: tuple[str, ...] = (
    "monitor_start_status",
    "monitor_stop_status",
    "monitor_state",
    "gate_start_status",
    "gate_stop_status",
    "gate_state",
    "gate_accent",
    "gate_execution_active",
    "gate_finalize_proc_id",
    "gate_execution_failure",
)


def aggregate_clan_status(statuses: Iterable[str]) -> str | None:
    """Return the shared aggregate agent-group display status."""
    return aggregate_agent_group_status(statuses)


def _copy_turn_status_presentation(target: Agent, source: Agent | None) -> None:
    """Copy or clear the monitor/gate fields that style a clan status label."""
    for field_name in _TURN_STATUS_PRESENTATION_FIELDS:
        if source is None and field_name == "gate_execution_active":
            setattr(target, field_name, False)
            continue
        setattr(
            target,
            field_name,
            None if source is None else getattr(source, field_name),
        )


def status_display_agent(agent: Agent) -> Agent:
    """Return the row whose status word *agent* presents.

    A clan container with exactly one running member mirrors that member's
    render-time status overlays through ``status_display_source``; every
    other row presents its own status.
    """
    return agent.status_display_source or agent


def apply_clan_container_status(
    container: Agent,
    members: Iterable[Agent],
    *,
    fallback: str,
) -> dict[int, str]:
    """Project a clan container's status from its direct members.

    Members are deduplicated by ``identity``, keeping the first occurrence.
    Aggregation uses :func:`aggregate_agent_group_effective_status` so a
    row-level bucket override (for example ``TESTED`` with bucket ``Done``)
    participates in the existing precedence ladder.

    When a clan has exactly one running member (``STARTING`` included) and
    the precedence-ladder aggregate bucket is ``Running``, the clan shows
    that member's status exactly: the stored label, the effective bucket
    (``Running`` or ``Starting``), and the monitor/gate presentation fields.
    The render-time overlays of the status word (``FINALIZING`` and the
    ``RETRYING (Ns)`` countdown) resolve through ``status_display_source``.
    A member that needs the user (asking, awaiting plan review, or failed)
    still outranks the running member via the ladder aggregate.

    When the aggregate bucket is Queued and exactly one unique member is
    queued, the clan attaches that member through ``wait_display_source``
    (dereferencing a sequential-agent-session root to its queued turn) so list-row
    and CLAN ``Status:`` extras can show the member's admission rank. Any
    other aggregate, including two queued members, clears the pointer so
    repeated projections cannot leave a stale rank after a companion queues
    or the lone waiter starts.

    Any non-mirrored aggregate, including an empty member list (which
    falls back to *fallback*), clears ``status_bucket``,
    ``status_display_source``, and those presentation fields. Clearing on
    every call keeps repeated projections (tree projection and both
    runner-slot refresh paths in ``agent_runner_slots.py``) idempotent after
    the source member changes or a second active member appears.
    """
    unique_members: list[Agent] = []
    seen: set[tuple[AgentType, str, str | None]] = set()
    for member in members:
        if member.identity in seen:
            continue
        seen.add(member.identity)
        unique_members.append(member)

    member_buckets = {
        id(member): agent_status_bucket(member) for member in unique_members
    }
    entries = tuple(
        (member.status, member_buckets[id(member)]) for member in unique_members
    )
    aggregate = aggregate_agent_group_effective_status(entries)
    aggregate_bucket = (
        None if aggregate is None else status_bucket_for_values(aggregate)
    )
    source_index = clan_status_source_index(entries)
    source = unique_members[source_index] if source_index is not None else None
    if source is not None:
        container.status = source.status
        container.status_bucket = member_buckets[id(source)]
        _copy_turn_status_presentation(container, source)
        container.status_display_source = source
    else:
        container.status = fallback if aggregate is None else aggregate
        container.status_bucket = None
        _copy_turn_status_presentation(container, None)
        container.status_display_source = None
    _set_clan_queued_wait_display_source(
        container,
        unique_members,
        aggregate_bucket,
        member_buckets,
    )
    return member_buckets


def _set_clan_queued_wait_display_source(
    container: Agent,
    unique_members: list[Agent],
    aggregate_bucket: str | None,
    member_buckets: dict[int, str],
) -> None:
    """Attach or clear the lone queued member's wait-display row."""
    queued_members = [
        member
        for member in unique_members
        if member_buckets[id(member)] == QUEUED_STATUS_BUCKET
    ]
    if aggregate_bucket == QUEUED_STATUS_BUCKET and len(queued_members) == 1:
        container.wait_display_source = wait_display_agent(queued_members[0])
        return
    container.wait_display_source = None


def clan_member_status_priority(
    status: str | None,
    retried_as_timestamp: str | None = None,
) -> int:
    """Return the within-clan display rank for one direct member.

    The rank intentionally differs from the Agents tab's top-level
    ``BY_STATUS`` bucket order. Starting rows share Running's rank, and a
    future bucket unknown to this presentation helper sorts after every known
    bucket.
    """
    bucket = status_bucket_for_values(status, retried_as_timestamp)
    return _CLAN_MEMBER_STATUS_PRIORITIES.get(
        bucket,
        len(_CLAN_MEMBER_STATUS_PRIORITIES),
    )
