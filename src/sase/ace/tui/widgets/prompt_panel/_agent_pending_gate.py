"""Compact zero-I/O PENDING GATE callout for the agent Context card."""

from __future__ import annotations

from collections.abc import Sequence

from rich.text import Text

from sase.gate_turn.state import GATE_GLYPH, GATE_SETTLED_GLYPH_COLOR

from ...models.agent import Agent
from ...models.agent_session_members import (
    concrete_agent_session_turn_rows,
    gate_row_is_settled,
)
from ...models.fold_state import FoldLevel
from ._agent_context_common import COLOR_REASON, COLOR_SUMMARY

PENDING_GATE_SECTION_ID = "pending-gate"
_PENDING_GATE_TITLE = "PENDING GATE"
_COLOR_HEADER = "bold #0BCDEC underline"
_EXCLUDED_GATE_KINDS = frozenset({"question", "plan", "epic_plan"})
_STATE_DISPLAY: dict[str, tuple[str, str]] = {
    "pending": (GATE_GLYPH, "bold #0BCDEC"),
    "settling": ("●", "bold green"),
    "answered": ("✓", GATE_SETTLED_GLYPH_COLOR),
    "completed": ("✓", GATE_SETTLED_GLYPH_COLOR),
    "failed": ("✗", "bold #FF5F5F"),
    "timeout": ("⧖", "bold #FF5F5F"),
    "stopped": ("⊘", GATE_SETTLED_GLYPH_COLOR),
    "lost": ("?", "bold #FF5F5F"),
}


def pending_custom_gate_turns(
    agent: Agent,
    *,
    session_turn_rows: Sequence[Agent] | None = None,
) -> tuple[Agent, ...]:
    """Return unsettled custom/sudo/launch gate turns for the compact callout.

    Question gates stay on ``QUESTIONS`` and plan-approval gates stay on
    ``SASE CONTEXT -> PLAN``. A directly selected gate row keeps its GATE
    section and never duplicates the callout.
    """
    if agent.is_gate:
        return ()
    turns: Sequence[Agent]
    if session_turn_rows is not None:
        turns = session_turn_rows
    elif agent.is_agent_session_container_row:
        turns = concrete_agent_session_turn_rows(agent)
    else:
        return ()
    return tuple(
        turn
        for turn in turns
        if turn.is_gate
        and not gate_row_is_settled(turn)
        and turn.gate_kind not in _EXCLUDED_GATE_KINDS
    )


def append_pending_gate_callout(
    text: Text,
    turns: Sequence[Agent],
    *,
    fold_level: FoldLevel | None = None,
) -> None:
    """Append the compact PENDING GATE block ahead of ``SASE CONTEXT``.

    Reads only in-memory gate fields. Never opens a bundle, decision file,
    or other path.
    """
    if not turns:
        return
    from ._helpers import append_major_section_divider, append_section_heading

    append_major_section_divider(text)
    if fold_level is not None:
        from ._agent_display_agent_session import append_agent_session_fold_heading

        append_agent_session_fold_heading(
            text,
            _PENDING_GATE_TITLE,
            section_id=PENDING_GATE_SECTION_ID,
            level=fold_level,
            count=len(turns),
            style=_COLOR_HEADER,
        )
        if fold_level == FoldLevel.COLLAPSED:
            return
    else:
        heading = Text(_PENDING_GATE_TITLE, style=_COLOR_HEADER)
        heading.append(f" · {len(turns)}", style="dim")
        append_section_heading(text, heading, section_id=PENDING_GATE_SECTION_ID)
    for turn in turns:
        _append_pending_gate_row(text, turn)


def _append_pending_gate_row(text: Text, turn: Agent) -> None:
    glyph, style = _STATE_DISPLAY.get(turn.gate_state or "", ("?", "dim"))
    label = turn.gate_label or turn.gate_kind or turn.gate_id or "gate"
    text.append(f"  {glyph} ", style=style)
    text.append(label, style=COLOR_REASON)
    if turn.gate_kind:
        text.append(" · ", style="dim")
        text.append(turn.gate_kind, style=COLOR_SUMMARY)
    if turn.gate_state:
        text.append(" · ", style="dim")
        text.append(turn.gate_state, style=style)
    text.append("\n")
    if turn.gate_reason:
        text.append(f"    {turn.gate_reason}\n", style=COLOR_REASON)


__all__ = [
    "PENDING_GATE_SECTION_ID",
    "append_pending_gate_callout",
    "pending_custom_gate_turns",
]
