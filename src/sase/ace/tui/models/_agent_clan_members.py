"""Member queries and per-bucket counts for rootless agent clans."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sase.agent.status_buckets import (
    QUEUED_STATUS_BUCKET,
    agent_is_asking,
    agent_status_bucket,
)

from .agent_nodes import is_agents_tab_agent_node
from .agent_session_members import (
    agent_row_is_in_flight,
    current_agent_session_turn_row,
    row_is_monitoring,
)

if TYPE_CHECKING:
    from .agent import Agent
    from .agent_types import AgentType

_CLAN_RUNNING_BUCKETS: frozenset[str] = frozenset({"Running", "Starting"})


@dataclass(frozen=True, slots=True)
class ClanStatusCounts:
    """Visible status counts for one clan's members.

    Queued counts refine the Waiting bucket and are excluded from waiting.
    Monitoring counts refine the Running bucket and are excluded from running.
    """

    awaiting: int = 0
    failed: int = 0
    running: int = 0
    monitoring: int = 0
    queued: int = 0
    waiting: int = 0
    unread: int = 0
    done: int = 0


def clan_members(agent: Agent) -> tuple[Agent, ...]:
    """Return already-loaded members belonging to ``agent``'s clan container."""
    clan_reference = agent.presented_clan_reference_name()
    if agent.is_clan_container:
        return tuple(
            child
            for child in agent.runtime_children
            if not child.is_clan_container
            and is_agents_tab_agent_node(child)
            and child.presented_clan_reference_name() == clan_reference
            and child.agent_clan_generation == agent.agent_clan_generation
        )
    # Legacy archives project parallel-agent-session metadata into a clan at the wire
    # boundary, but directly constructed compatibility fixtures may still carry
    # only the old marker.
    if not agent.agent_session_parallel:
        return ()
    return tuple(
        child
        for child in agent.runtime_children
        if child is not agent and child.agent_session_parallel
    )


def clan_lone_stopped_member(agent: Agent) -> Agent | None:
    """Return the clan's single member that needs the user, if any.

    Matches the header's ``stopped`` count: a unique direct member counts
    when ``agent_status_bucket(member) == "Stopped"`` or
    ``agent_is_asking(member.status)``, unless it is only monitoring under a
    start label such as ``QUESTION``. Nested clan containers are never
    members, so this cannot recurse. Returns ``None`` for a non-clan row
    and when zero or two-or-more unique members need the user.
    """
    if not agent.is_clan_container:
        return None
    stopped: list[Agent] = []
    seen: set[tuple[AgentType, str, str | None]] = set()
    for member in clan_members(agent):
        if member.identity in seen:
            continue
        seen.add(member.identity)
        bucket = agent_status_bucket(member)
        if row_is_monitoring(member, bucket):
            continue
        if bucket == "Stopped" or agent_is_asking(member.status):
            stopped.append(member)
            if len(stopped) > 1:
                return None
    if len(stopped) != 1:
        return None
    return stopped[0]


def _clan_members_in_buckets(
    agent: Agent,
    buckets: Collection[str],
) -> tuple[Agent, ...]:
    """Return the clan's unique members whose status bucket is in ``buckets``.

    Uses the same effective buckets as :func:`clan_member_counts`. The first
    occurrence of each identity in ``clan_members()`` order decides whether
    that member qualifies. Returns ``()`` for a non-clan row.
    """
    if not agent.is_clan_container:
        return ()
    matches: list[Agent] = []
    seen: set[tuple[AgentType, str, str | None]] = set()
    for member in clan_members(agent):
        if member.identity in seen:
            continue
        seen.add(member.identity)
        if agent_status_bucket(member) in buckets:
            matches.append(member)
    return tuple(matches)


def clan_running_members(agent: Agent) -> tuple[Agent, ...]:
    """Return the clan's unique running members in ``clan_members()`` order.

    Matches the clan row's ``R`` count chip: a unique direct clan member
    counts when ``agent_status_bucket(member)`` is in
    ``_CLAN_RUNNING_BUCKETS`` (``"Running"`` or ``"Starting"``), so a
    ``FINALIZING`` or ``RETRYING`` overlay still counts while its bucket
    stays Running. Members only waiting on a live monitor belong to
    :func:`clan_monitoring_members` instead. Returns ``()`` for a non-clan
    row.
    """
    return tuple(
        member
        for member in _clan_members_in_buckets(agent, _CLAN_RUNNING_BUCKETS)
        if not row_is_monitoring(member, agent_status_bucket(member))
    )


def clan_monitoring_members(agent: Agent) -> tuple[Agent, ...]:
    """Return the clan's unique monitoring members in ``clan_members()`` order.

    Matches the clan row's ``M`` count chip: a unique direct clan member
    counts when :func:`row_is_monitoring` holds for its effective bucket.
    Returns ``()`` for a non-clan row.
    """
    return tuple(
        member
        for member in _clan_members_in_buckets(agent, ("Running",))
        if row_is_monitoring(member, agent_status_bucket(member))
    )


def clan_stopped_members(agent: Agent) -> tuple[Agent, ...]:
    """Return the clan's unique stopped members in ``clan_members()`` order.

    Matches the clan row's ``S`` count chip: a unique direct clan member
    counts when ``agent_status_bucket(member) == "Stopped"``. Unlike
    :func:`clan_lone_stopped_member`, an asking status outside that bucket
    does not count. Returns ``()`` for a non-clan row.
    """
    return _clan_members_in_buckets(agent, ("Stopped",))


def clan_failed_members(agent: Agent) -> tuple[Agent, ...]:
    """Return the clan's unique failed members in ``clan_members()`` order.

    Matches the clan row's ``F`` count chip: a unique direct clan member
    counts when ``agent_status_bucket(member) == "Failed"``, whatever the
    other members are doing. Returns ``()`` for a non-clan row.
    """
    return _clan_members_in_buckets(agent, ("Failed",))


def clan_running_lane_rows(agent: Agent) -> tuple[Agent, ...]:
    """Return the clan's own in-flight member rows, one per running lane.

    Each row is a direct clan member, never a turn nested inside one of the
    clan's sequential agent sessions: a session lane is represented by the agent session
    row itself so it contributes the session total rather than the runtime of
    whichever turn is currently executing. A session lane counts as in
    flight while any of its turns is executing, which outlives the agent session
    root row's own status and ``stop_time``. Nested clan containers are not
    clan members (matching :func:`clan_members` and the lane counts in
    ``sase_agent_status_counts``), so they are not walked.
    """
    if not agent.is_clan_container:
        return ()
    rows: list[Agent] = []
    seen: set[tuple[AgentType, str, str | None]] = set()
    for member in clan_members(agent):
        if current_agent_session_turn_row(
            member
        ) is None and not agent_row_is_in_flight(member):
            continue
        if member.identity in seen:
            continue
        seen.add(member.identity)
        rows.append(member)
    return tuple(rows)


def clan_project_labels(agent: Agent) -> tuple[str, ...]:
    """Return the clan's member project labels, dominant project first.

    Computed at render time from :func:`clan_members` — the same direct
    members that feed the count chip — so the label always matches the
    members the chip counts. Each member contributes ``member.project_label``;
    members with neither a display name nor a project file are skipped. Labels
    de-duplicate case-insensitively, keeping the first spelling seen, and sort
    by member count descending, then case-folded label. Returns ``()`` for
    non-clan rows and for clans with no project members.
    """
    if not agent.is_clan_container:
        return ()
    counts: dict[str, int] = {}
    spellings: dict[str, str] = {}
    seen: set[tuple[AgentType, str, str | None]] = set()
    for member in clan_members(agent):
        if member.identity in seen:
            continue
        seen.add(member.identity)
        label = member.project_label or ""
        if not label:
            continue
        folded = label.casefold()
        if folded not in spellings:
            spellings[folded] = label
            counts[folded] = 0
        counts[folded] += 1
    return tuple(
        spellings[folded]
        for folded in sorted(counts, key=lambda key: (-counts[key], key))
    )


def clan_member_counts(
    agent: Agent,
    unread_ids: Collection[tuple[AgentType, str, str | None]] = (),
) -> ClanStatusCounts:
    """Count a clan container's loaded members by display bucket."""
    awaiting = failed = running = monitoring = queued = waiting = unread = done = 0
    seen: set[tuple[AgentType, str, str | None]] = set()
    for member in clan_members(agent):
        if member.identity in seen:
            continue
        seen.add(member.identity)
        bucket = agent_status_bucket(member)
        is_unread = member.identity in unread_ids
        if is_unread:
            unread += 1
        if bucket == "Stopped":
            awaiting += 1
        elif bucket == "Failed":
            failed += 1
        elif row_is_monitoring(member, bucket):
            monitoring += 1
        elif bucket in _CLAN_RUNNING_BUCKETS:
            running += 1
        elif bucket == QUEUED_STATUS_BUCKET:
            queued += 1
        elif bucket == "Waiting":
            waiting += 1
        elif bucket == "Done" and not is_unread:
            done += 1
    return ClanStatusCounts(
        awaiting=awaiting,
        failed=failed,
        running=running,
        monitoring=monitoring,
        queued=queued,
        waiting=waiting,
        unread=unread,
        done=done,
    )
