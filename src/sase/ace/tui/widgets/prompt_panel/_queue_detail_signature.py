"""Compare what an agent's detail says about the queue, apart from passing time.

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

from datetime import datetime

from ...models.agent import Agent
from ...models.agent_runner_slots import RunnerCapacitySnapshot

# Ages count from a request, so any fixed earlier time draws them all as zero.
_FIXED_NOW = datetime(2000, 1, 1)


def queue_detail_signature(
    agent: Agent, capacity: RunnerCapacitySnapshot | None
) -> tuple[object, ...]:
    """Return the ``Queue:`` field and ladder content for the open detail."""
    from ._agent_queue_field import build_queue_section
    from ._agent_queue_section import runner_queue_selection
    from ._clan_queue_line import build_clan_queue_section

    selection = runner_queue_selection(agent, capacity)
    section = (
        build_clan_queue_section(agent, now=_FIXED_NOW)
        if agent.is_clan_container
        else build_queue_section(agent, selection, now=_FIXED_NOW)
    )
    field = (
        ()
        if section is None
        else tuple(
            (line.plain, tuple(line.spans))
            for line in (*section.role_lines, *section.lines)
        )
    )
    if selection is None or agent.is_clan_container:
        return (field, None)
    return (
        field,
        (
            selection.queue,
            selection.total,
            selection.blocked_count,
            selection.occupied_capacity,
            selection.effective_limit,
        ),
    )
