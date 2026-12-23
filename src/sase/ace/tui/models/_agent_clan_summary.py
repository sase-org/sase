"""Summary status counts that project agent containers onto concrete rows."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sase.agent.status_buckets import (
    QUEUED_STATUS_BUCKET,
    agent_is_asking,
    agent_status_bucket,
)

from ._agent_clan_members import clan_members
from .agent_nodes import is_agents_tab_agent_node
from .agent_session_members import (
    ConcreteAgentStatus,
    concrete_agent_statuses,
    is_sequential_agent_session_container,
    row_is_monitoring,
)
from .agent_status import DISMISSABLE_STATUSES

if TYPE_CHECKING:
    from .agent import Agent
    from .agent_types import AgentType


@dataclass(frozen=True, slots=True)
class _AgentSummaryStatusCounts:
    """Summary counts with queued rows excluded from the Waiting bucket.

    ``monitoring`` rows are excluded from ``running``. ``in_flight`` keeps the
    combined tally the runner-slot estimate reads, so splitting the displayed
    counts cannot change queue behavior.
    """

    total: int = 0
    stopped: int = 0
    running: int = 0
    monitoring: int = 0
    in_flight: int = 0
    queued: int = 0
    waiting: int = 0
    failed: int = 0
    unread: int = 0
    done: int = 0


@dataclass(frozen=True, slots=True)
class _ProjectedSummaryAgent:
    """Concrete status projection plus summary-only counting context."""

    status: ConcreteAgentStatus
    projected_from_container: bool
    is_unread: bool


def agent_summary_status_counts(
    agents: Iterable[Agent],
    unread_ids: Collection[tuple[AgentType, str, str | None]],
) -> _AgentSummaryStatusCounts:
    """Project containers into concrete-agent status counts for summaries."""
    projected = _dedupe_summary_projections(
        projection
        for agent in agents
        for projection in _summary_projections(agent, unread_ids)
    )
    return _status_counts_for_projections(projected)


def sase_agent_status_counts(
    agents: Iterable[Agent],
    unread_ids: Collection[tuple[AgentType, str, str | None]],
) -> _AgentSummaryStatusCounts:
    """Count deduplicated Agents-tab agent nodes by status."""
    projected = _dedupe_summary_projections(
        projection
        for agent in agents
        for projection in _lane_summary_projections(agent, unread_ids)
    )
    return _status_counts_for_projections(projected)


def _status_counts_for_projections(
    projected: Iterable[_ProjectedSummaryAgent],
) -> _AgentSummaryStatusCounts:
    total = stopped = running = monitoring = in_flight = 0
    queued = waiting = failed = unread = done = 0
    for projection in projected:
        projected_agent = projection.status.agent
        bucket = projection.status.bucket
        total += 1
        if bucket == QUEUED_STATUS_BUCKET:
            queued += 1
        if projection.is_unread:
            unread += 1
        needs_user = agent_is_asking(projected_agent.status) or bucket == "Stopped"
        counts_as_in_flight = not needs_user and (
            (bucket == "Running" and projected_agent.status not in DISMISSABLE_STATUSES)
            or (bucket == "Starting" and projection.projected_from_container)
        )
        if counts_as_in_flight:
            in_flight += 1
        # A live monitor may be named ``QUESTION`` or ``DONE``, so its explicit
        # Running bucket decides before the raw status-word checks below.
        if row_is_monitoring(projected_agent, bucket):
            monitoring += 1
        elif needs_user:
            stopped += 1
        elif bucket == "Failed":
            failed += 1
        elif bucket == "Waiting":
            waiting += 1
        elif bucket == "Done":
            if not projection.is_unread:
                done += 1
        elif counts_as_in_flight:
            running += 1
    return _AgentSummaryStatusCounts(
        total=total,
        stopped=stopped,
        running=running,
        monitoring=monitoring,
        in_flight=in_flight,
        queued=queued,
        waiting=waiting,
        failed=failed,
        unread=unread,
        done=done,
    )


def agent_status_projections(
    agents: Iterable[Agent],
) -> tuple[ConcreteAgentStatus, ...]:
    """Return deduped concrete rows and effective buckets for summaries."""
    projected = _dedupe_summary_projections(
        projection for agent in agents for projection in _summary_projections(agent, ())
    )
    return tuple(projection.status for projection in projected)


def _lane_summary_projections(
    agent: Agent,
    unread_ids: Collection[tuple[AgentType, str, str | None]],
    *,
    projected_from_container: bool = False,
) -> tuple[_ProjectedSummaryAgent, ...]:
    if agent.is_clan_container:
        return tuple(
            projection
            for member in clan_members(agent)
            for projection in _lane_summary_projections(
                member,
                unread_ids,
                projected_from_container=True,
            )
        )
    if not is_agents_tab_agent_node(agent):
        return ()
    return (
        _ProjectedSummaryAgent(
            status=ConcreteAgentStatus(
                agent=agent,
                bucket=agent_status_bucket(agent),
            ),
            projected_from_container=projected_from_container,
            is_unread=agent.identity in unread_ids,
        ),
    )


def _summary_projections(
    agent: Agent,
    unread_ids: Collection[tuple[AgentType, str, str | None]],
) -> tuple[_ProjectedSummaryAgent, ...]:
    members = (
        clan_members(agent)
        if agent.is_clan_container or agent.agent_session_parallel
        else ()
    )
    if members:
        if agent.is_clan_container:
            projected = tuple(
                projection
                for member in members
                for projection in _summary_projections(member, unread_ids)
            )
        else:
            # Preserve the legacy parallel-agent-session projection: only the loaded
            # parallel members replace their compatibility aggregate root.
            projected = tuple(
                _ProjectedSummaryAgent(
                    status=status,
                    projected_from_container=True,
                    is_unread=status.agent.identity in unread_ids,
                )
                for member in members
                for status in concrete_agent_statuses(member)
            )
        projected = tuple(
            _ProjectedSummaryAgent(
                status=item.status,
                projected_from_container=True,
                is_unread=item.is_unread,
            )
            for item in projected
        )
    else:
        statuses = concrete_agent_statuses(agent)
        projected_from_container = is_sequential_agent_session_container(agent) or any(
            status.agent.identity != agent.identity for status in statuses
        )
        projected = tuple(
            _ProjectedSummaryAgent(
                status=status,
                projected_from_container=projected_from_container,
                is_unread=status.agent.identity in unread_ids,
            )
            for status in statuses
        )

    if (
        projected
        and agent.identity in unread_ids
        and not any(item.is_unread for item in projected)
    ):
        last = projected[-1]
        projected = (
            *projected[:-1],
            _ProjectedSummaryAgent(
                status=last.status,
                projected_from_container=last.projected_from_container,
                is_unread=True,
            ),
        )
    return projected


def _dedupe_summary_projections(
    projections: Iterable[_ProjectedSummaryAgent],
) -> tuple[_ProjectedSummaryAgent, ...]:
    ordered: list[_ProjectedSummaryAgent] = []
    position_by_identity: dict[tuple[AgentType, str, str | None], int] = {}
    for projection in projections:
        identity = projection.status.agent.identity
        existing_position = position_by_identity.get(identity)
        if existing_position is None:
            position_by_identity[identity] = len(ordered)
            ordered.append(projection)
            continue
        existing = ordered[existing_position]
        if (projection.is_unread and not existing.is_unread) or (
            projection.projected_from_container
            and not existing.projected_from_container
        ):
            ordered[existing_position] = _ProjectedSummaryAgent(
                status=existing.status,
                projected_from_container=(
                    existing.projected_from_container
                    or projection.projected_from_container
                ),
                is_unread=existing.is_unread or projection.is_unread,
            )
    return tuple(ordered)
