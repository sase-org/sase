"""Resolve an authored ``<M>x`` budget for the detail pane.

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

from rich.text import Text

from sase.macro.queue_units import queue_multiplier_units

from ...models.agent import Agent
from ...models.agent_runner_slots import format_capacity_value
from ._agent_wait_section import authored_admission_limit


def append_multiplier_budget_note(
    text: Text, agent: Agent, *, style: str, raised_style: str, unit: str = ""
) -> None:
    """Append `` (2.0, raised to 4.0)``, or nothing when no units are known."""
    units, raised_to = _multiplier_budget_units(agent)
    if units is None:
        return
    text.append(f" ({format_capacity_value(units)}{unit}", style=style)
    if raised_to is not None:
        text.append(
            f", raised to {format_capacity_value(raised_to)}", style=raised_style
        )
    text.append(")", style=style)


def _multiplier_budget_units(agent: Agent) -> tuple[float | None, float | None]:
    """Return *agent*'s multiplier in units, and the higher limit it is raised to.

    The second value is set only when admission uses more than the multiplier
    comes to. Without a machine limit the known admission limit stands in.
    """
    admission_limit = authored_admission_limit(agent)
    units = queue_multiplier_units(
        agent.queue_capacity_multiplier, agent.runner_effective_limit
    )
    if units is None:
        return admission_limit, None
    if admission_limit is not None and admission_limit > units:
        return units, admission_limit
    return units, None
