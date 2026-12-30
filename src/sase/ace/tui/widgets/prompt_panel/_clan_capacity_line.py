"""The CLAN card's ``Capacity:`` line.

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

from rich.text import Text

from ...models._multiplier_budget import format_budget_units
from ...models.agent import Agent
from ...models.agent_runner_slots import format_capacity_value
from .._clan_queue_budget import clan_queue_budget


def append_clan_capacity(text: Text, agent: Agent, *, label_style: str) -> None:
    """Append the budget each counted member has, or a breakdown when they differ."""
    budget = clan_queue_budget(agent)
    badge = budget.badge
    if badge is None:
        return
    text.append("Capacity: ", style=label_style)
    if badge.label == "*":
        breakdown = " · ".join(
            (
                "not set"
                if label is None
                else format_budget_units(label, budget.units_for(label))
            )
            + f" ×{count}"
            for label, count in budget.counts
        )
        description = f"varies by member · {breakdown}"
    elif badge.label == "0":
        description = "legacy 0 per member"
    elif badge.label.endswith("x"):
        description = f"{badge.label} budget per member"
        if badge.units is not None:
            units = format_capacity_value(badge.units, minimum_decimal=False)
            description += f" ({units} capacity units)"
    else:
        description = f"{badge.label} capacity units per member"
    text.append(description, style=badge.number_style)
    if budget.unfinished_only:
        text.append(" (unfinished only)", style="dim")
    text.append("\n")
