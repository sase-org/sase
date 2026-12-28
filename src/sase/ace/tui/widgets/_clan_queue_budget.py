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
    """Counts by badge label, most common first and unset (``None``) last."""

    counts: tuple[tuple[str | None, int], ...] = ()
    unfinished_only: bool = False
    over_limit: bool = False

    @property
    def badge(self) -> QueueBudgetBadge | None:
        if not self.counts:
            return None
        label = self.counts[0][0] if len(self.counts) == 1 else "*"
        return QueueBudgetBadge(label, self.over_limit) if label is not None else None


def clan_queue_budget(agent: Agent) -> ClanQueueBudget:
    """Count unfinished members, falling back to all once the clan finishes."""
    if not agent.is_clan_container:
        return ClanQueueBudget()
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
    over_limit = False
    for member in counted:
        badge = agent_queue_budget_badge(member)
        counts[badge.label if badge else None] += 1
        if badge is not None and badge.over_limit:
            over_limit = True
    labels = sorted(counts, key=lambda label: (label is None, -counts[label], label))
    return ClanQueueBudget(
        counts=tuple((label, counts[label]) for label in labels),
        unfinished_only=len(counted) < len(members),
        over_limit=over_limit,
    )


def append_clan_queue_budget_badge(text: Text, budget: ClanQueueBudget) -> None:
    """Append the budget after the optional clan project label."""
    badge = budget.badge
    if badge is not None:
        badge.append_to(text, pad=bool(text) and not text.plain.endswith(" "))
