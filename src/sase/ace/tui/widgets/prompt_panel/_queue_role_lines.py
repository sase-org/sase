"""Extra ``<role> turns:`` lines for the ``Queue:`` field.

A turn with ``%queue(..., role=...)`` records each role's settings in
``queue_roles``. Another role's settings appear below the turn's own line so
they can be checked before any turn of that role exists. A turn running as
that role shows them as its own limit and priority instead, unless it borrowed
the role via ``role_grant``.

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

from typing import Any

from rich.text import Text

from sase.agent.status_buckets import agent_status_bucket
from sase.core.runner_slots import WORKER_ROLE
from sase.core.runner_slots.queue_roles import read_queue_roles

from ...models._queue_budget import FINISHED_BUCKETS, queue_settings_row, turn_role
from ...models._row_urgency import level_in_place_of_limit, row_urgency
from ...models.agent import Agent
from ...models.agent_session_members import (
    concrete_agent_session_turn_rows,
    current_agent_session_turn_row,
    is_sequential_agent_session_container,
)
from .._queue_weight_badge import (
    QUEUE_CAPACITY_BADGE_NUMBER_STYLE,
    QUEUE_WEIGHT_BADGE_NUMBER_STYLE,
    urgency_label,
)
from .._role_grant_mark import ROLE_GRANT_COLOR, role_grant_turn
from ._queue_own_limit import own_limit_text, urgency_text
from ._queue_reason import (
    QUEUE_DIM_STYLE,
    QUEUE_WORD_STYLE,
    QueueReasonFacts,
    format_amount,
    format_units,
    queue_share,
)


def queue_role_field_lines(
    agent: Agent,
    *,
    machine_limit: float | None,
    remote: str | None,
) -> tuple[Text, ...]:
    """Return one ``<role> turns: ...`` line per other role in ``queue_roles``.

    Left out once the session is finished, and hidden for a role while the
    turn is actively borrowing it.
    """
    if agent_status_bucket(agent) in FINISHED_BUCKETS:
        return ()
    turn = _role_lines_turn(agent)
    roles = (
        read_queue_roles({"queue_roles": turn.queue_roles}) if turn.queue_roles else {}
    )
    level = _level_for_later_turns(agent)
    if level is not None:
        roles = {WORKER_ROLE: {}, **roles}
    own_role = turn_role(turn)
    borrowed_role = _active_borrowed_role(agent)
    lines: list[Text] = []
    for role, fields in sorted(roles.items()):
        if role == own_role or role == borrowed_role:
            continue
        line = _format_role_line(
            role,
            fields,
            machine_limit=machine_limit,
            remote=remote,
            level=level if role == WORKER_ROLE else None,
        )
        if line is not None:
            lines.append(line)
    return tuple(lines)


def _level_for_later_turns(agent: Agent) -> int | None:
    """Return a typed level that covers the session's workers, but not this turn."""
    turn = queue_settings_row(agent)
    view = None if turn is None else row_urgency(turn)
    if turn is None or view is None or view.covers_turn:
        return None
    return level_in_place_of_limit(turn)


def _level_text(level: int) -> Text:
    return Text(urgency_label(level), style=QUEUE_CAPACITY_BADGE_NUMBER_STYLE)


def _role_lines_turn(agent: Agent) -> Agent:
    if agent.wait_display_source is not None:
        turn = agent.wait_display_source
    elif is_sequential_agent_session_container(agent):
        turn = current_agent_session_turn_row(agent) or next(
            (
                row
                for row in reversed(concrete_agent_session_turn_rows(agent))
                if not row.is_monitor and not row.is_gate
            ),
            agent,
        )
    else:
        turn = agent
    if turn.queue_roles is None and turn.is_workflow_step_child:
        return agent
    return turn


def _active_borrowed_role(agent: Agent) -> str | None:
    found = role_grant_turn(agent)
    if found is None:
        return None
    _turn, grant, going = found
    if not going or grant.get("ended_at"):
        return None
    return str(grant["role"])


def _format_role_line(
    role: str,
    fields: dict[str, Any],
    *,
    machine_limit: float | None,
    remote: str | None,
    level: int | None = None,
) -> Text | None:
    parts: list[Text] = []
    if "weight" in fields:
        weight = float(fields["weight"])
        text = Text("need ", style=QUEUE_WORD_STYLE)
        text.append(format_amount(weight), style=QUEUE_WEIGHT_BADGE_NUMBER_STYLE)
        text.append(format_units(weight).removeprefix(format_amount(weight)))
        parts.append(text)
    capacity = fields.get("queue_capacity")
    multiplier = fields.get("queue_capacity_multiplier")
    if capacity is not None or multiplier is not None:
        limit = own_limit_text(
            QueueReasonFacts(
                own_limit=True,
                machine_limit=machine_limit,
                capacity=capacity,
                share=queue_share(multiplier, machine_limit),
            ),
            remote=remote,
            finished=False,
        )
        if limit is not None:
            parts.append(limit)
    if "priority" in fields:
        parts.append(Text(f"priority {fields['priority']}", style=QUEUE_WORD_STYLE))
    if level is not None:
        parts.append(urgency_text(level) if parts else _level_text(level))
    if not parts:
        return None
    line = Text()
    line.append(f"{role} turns:", style=ROLE_GRANT_COLOR)
    line.append(" ")
    for index, part in enumerate(parts):
        if index:
            line.append(" · ", style=QUEUE_DIM_STYLE)
        line.append_text(part)
    return line


__all__ = ["queue_role_field_lines"]
