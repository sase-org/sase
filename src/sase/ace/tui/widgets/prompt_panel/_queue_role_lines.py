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
from sase.core.runner_slots.queue_roles import read_queue_roles

from ...models._queue_budget import FINISHED_BUCKETS, turn_role
from ...models.agent import Agent
from ...models.agent_session_members import (
    concrete_agent_session_turn_rows,
    current_agent_session_turn_row,
    is_sequential_agent_session_container,
)
from .._queue_weight_badge import QUEUE_WEIGHT_BADGE_NUMBER_STYLE
from .._role_grant_mark import ROLE_GRANT_COLOR, role_grant_turn
from ._queue_own_limit import own_limit_text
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
    if not turn.queue_roles:
        return ()
    roles = read_queue_roles({"queue_roles": turn.queue_roles})
    if not roles:
        return ()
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
        )
        if line is not None:
            lines.append(line)
    return tuple(lines)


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
