"""Summarize the queue budgets shown on a clan's direct member rows."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from rich.text import Text

from sase.agent.status_buckets import agent_status_bucket

from ..models._agent_clan import clan_members
from ..models.agent import Agent, AgentType
from ._queue_weight_badge import QueueBudgetBadge, agent_queue_budget_badge


@dataclass(frozen=True, slots=True)
class ClanQueueBudget:
    """Counts by badge label, most common first and unset (``None``) last.

    ``shares`` pairs a multiplier label with its machine limit and what it comes to
    there, when every member that knows its machine limit agrees. Counts stay keyed
    by the authored label, so a member that has not learned the limit yet cannot
    split the clan badge.
    """

    counts: tuple[tuple[str | None, int], ...] = ()
    unfinished_only: bool = False
    over_limit: bool = False
    shares: tuple[tuple[str, float, float], ...] = ()

    def share_for(self, label: str | None) -> tuple[float, float] | None:
        """Return the machine limit and units agreed for *label*, if known."""
        return next(
            ((limit, units) for name, limit, units in self.shares if name == label),
            None,
        )

    @property
    def badge(self) -> QueueBudgetBadge | None:
        if not self.counts:
            return None
        label = self.counts[0][0] if len(self.counts) == 1 else "*"
        if label is None:
            return None
        share = self.share_for(label)
        return QueueBudgetBadge(
            label, self.over_limit, None if share is None else share[1]
        )


def clan_queue_budget(agent: Agent) -> ClanQueueBudget:
    """Count unfinished members, falling back to all once the clan finishes."""
    if not agent.is_clan_container:
        return ClanQueueBudget()
    from ..models._queue_budget import queue_machine_limit

    members: dict[tuple[AgentType, str, str | None], Agent] = {}
    for member in clan_members(agent):
        members.setdefault(member.identity, member)
    unfinished = [
        member
        for member in members.values()
        if agent_status_bucket(member) not in ("Done", "Failed")
    ]
    counted = unfinished or members.values()
    counts: Counter[str | None] = Counter()
    known_shares: dict[str, dict[float, float]] = {}
    over_limit = False
    for member in counted:
        badge = agent_queue_budget_badge(member)
        if badge is not None and badge.typed_limit is not None:
            # This counts limits, and the typed one is the limit that applies.
            badge = badge.typed_limit
        counts[badge.label if badge else None] += 1
        if badge is None:
            continue
        if badge.over_limit:
            over_limit = True
        limit = None if agent.fleet_origin_alias else queue_machine_limit(member)
        if badge.units is not None and limit is not None:
            known_shares.setdefault(badge.label, {})[limit] = badge.units
    labels = sorted(counts, key=lambda label: (label is None, -counts[label], label))
    return ClanQueueBudget(
        counts=tuple((label, counts[label]) for label in labels),
        unfinished_only=len(counted) < len(members),
        over_limit=over_limit,
        shares=tuple(
            (label, *next(iter(by_limit.items())))
            for label, by_limit in sorted(known_shares.items())
            if len(by_limit) == 1
        ),
    )


def append_clan_queue_budget_badge(text: Text, budget: ClanQueueBudget) -> None:
    """Append the budget after the optional clan project label."""
    badge = budget.badge
    if badge is not None:
        badge.append_to(text, pad=bool(text) and not text.plain.endswith(" "))
