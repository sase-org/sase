"""The deck header's ``Role:`` lines: a role asked for mid-turn, and why.

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

from datetime import datetime

from rich.text import Text

from sase.core.time import parse_local, to_local

from ...models.agent import Agent
from .._role_grant_mark import ROLE_GRANT_COLOR, role_grant_turn
from ._queue_reason import QUEUE_DIM_STYLE, format_units


def role_field_lines(agent: Agent, *, now: datetime) -> tuple[Text, ...]:
    """Return the story of the role that *agent*'s turn asked for, then its reason.

    The ``Queue:`` field keeps the numbers, so this names units only for a wait.
    """
    found = role_grant_turn(agent)
    if found is None:
        return ()
    turn, grant, going = found

    def at(value: object) -> str | None:
        return _clock(value, now)

    asked = at(grant.get("requested_at"))
    granted = at(grant.get("granted_at"))
    ended = at(grant.get("ended_at"))
    units = format_units(float(grant["weight"]))
    how = grant["how"]
    over = bool(grant.get("ended_at")) or not going

    parts: list[str] = []
    if over and granted:
        ended = ended or at(turn.stop_time)
        parts.append(f"granted {granted}")
        if ended:
            parts.append(f"ended {ended}")
    elif granted:
        parts += (
            [f"asked and granted {granted}"]
            if how == "at_once"
            else [f"asked {asked}", f"granted {granted}"]
        )
        parts.append("until this turn ends")
    else:
        parts.append(f"asked {asked}" if asked else "asked")
        if over:
            handed_on = how == "handed_on" and grant.get("ended_at")
            parts.append("moved to the next turn" if handed_on else "never granted")
        elif how == "handed_on":
            parts.append(f"next turn waits for {units}")
        else:
            parts.append(f"starts by itself when {units} fit")

    story = Text()
    story.append(grant["role"], style=ROLE_GRANT_COLOR)
    for part in parts:
        story.append(f" · {part}", style=QUEUE_DIM_STYLE)
    reason = " ".join(str(grant.get("reason") or "").split())
    return (story, Text(f"“{reason}”")) if reason else (story,)


def _clock(value: object, now: datetime) -> str | None:
    """Return a local time of day, with the date when it was another day."""
    moment = parse_local(value) if isinstance(value, (str, datetime)) else None
    if moment is None:
        return None
    local = to_local(moment)
    same_day = local.date() == to_local(now).date()
    return local.strftime("%H:%M" if same_day else "%b %-d %H:%M")


__all__ = ["role_field_lines"]
