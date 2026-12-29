"""Responsive per-turn lanes for agent_session container detail panels."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, RenderResult
from rich.table import Table
from rich.text import Text

from sase.ace.hooks.timestamps import format_duration
from sase.core.time import local_now
from sase.gate_turn.state import GATE_FAILURE_GLYPH_COLOR, GATE_GLYPH
from sase.llm_provider.model_label import model_value_text
from sase.monitor_state import MONITOR_GLYPH, MONITOR_GLYPH_COLOR

from ...models._session_turn_detail import turn_display_row
from ...models.agent import Agent
from ...models.agent_session_members import concrete_agent_session_turn_rows
from .._agent_list_styling import _AGENT_NAME_ANNOTATION_STYLE, _STEP_TYPE_COLORS
from ._agent_context_common import (
    COLOR_EMPTY,
    COLOR_REASON,
    REASON_GLYPH,
    normalize_context_display,
)
from ._agent_display_agent_session import agent_session_member_label
from ._helpers import PROMPT_PANEL_LINE_CELL_LIMIT, wrap_text_by_cells

if TYPE_CHECKING:
    from sase.monitor.presentation import MonitorName

TURN_SECTION_ID = "turns"
#: Pre-rename fold-section id (``turns``). Read for compatibility, never written.
LEGACY_TURN_SECTION_ID = "shells"
TURN_FIELD_LABEL = "Turns: "
TURN_FIELD_LABEL_STYLE = "bold #87D7FF"
TURN_LANE_LIMIT = 12
_TURN_LANE_LABEL_STYLE = _AGENT_NAME_ANNOTATION_STYLE
_TURN_LANE_SEPARATOR = " · "
_TURN_LANE_SEPARATOR_STYLE = "dim"
_TURN_LANE_DEFAULT_STYLE = "dim #AF87D7"
_TURN_LANE_TAIL_STYLE = "dim italic"
_TURN_MONITOR_GLYPH_STYLE = f"bold {MONITOR_GLYPH_COLOR}"
_TURN_MONITOR_NAME_STYLES = {
    "label": "bold",
    "command": _STEP_TYPE_COLORS["bash"],
    "fallback": COLOR_EMPTY,
}
_TURN_GATE_GLYPH_STYLE = "bold #0BCDEC"
_TURN_GATE_SETTLED_GLYPH_STYLE = "#9E9E9E"
_TURN_GATE_FAILED_GLYPH_STYLE = f"bold {GATE_FAILURE_GLYPH_COLOR}"
_TURN_GATE_TITLE_STYLE = "#0BCDEC"
_TURN_GATE_STATE_STYLE = "dim #9E9E9E"
_TURN_GATE_DEADLINE_STYLE = "#D7D7AF"
_TURN_GATE_PLACEHOLDER = "decision"
_TURN_CONTINUATION_INDENT = 2


@dataclass(frozen=True, slots=True)
class _AgentTurnLane:
    """One concrete LLM agent turn in a agent_session metadata lane."""

    label: str
    value: Text


@dataclass(frozen=True, slots=True)
class _MonitorTurnLane:
    """One named-proc monitor lane in a agent_session metadata lane."""

    label: str
    name: MonitorName
    reason: str | None


@dataclass(frozen=True, slots=True)
class _GateTurnLane:
    """One human-decision gate-turn lane in a agent_session metadata lane."""

    label: str
    title: str | None
    gate_state: str | None
    timeout_seconds: float | None
    start_time: datetime | None


type TurnLane = _AgentTurnLane | _MonitorTurnLane | _GateTurnLane


def build_agent_session_turn_lanes(
    agent: Agent,
    *,
    turn_rows: Sequence[Agent] | None = None,
) -> tuple[TurnLane, ...]:
    """Build one labelled turn lane per concrete agent_session turn."""
    agent_session_name = agent.presented_agent_name or ""
    lanes: list[TurnLane] = []
    for member in (
        concrete_agent_session_turn_rows(agent) if turn_rows is None else turn_rows
    ):
        label = agent_session_member_label(member, agent_session_name)
        if member.is_monitor:
            # Use-site import: monitor sentences stay out of the TUI startup
            # closure (see test_tui_app_import_stays_under_startup_budget).
            from ._agent_monitor_story import monitor_display_name

            shown = turn_display_row(agent, member)
            lanes.append(
                _MonitorTurnLane(
                    label=label,
                    name=monitor_display_name(shown),
                    reason=shown.monitor_reason,
                )
            )
            continue
        if member.is_gate:
            member = turn_display_row(agent, member)
            lanes.append(
                _GateTurnLane(
                    label=label,
                    title=member.gate_label or member.gate_kind or member.gate_id,
                    gate_state=member.gate_state,
                    timeout_seconds=member.gate_timeout_seconds,
                    start_time=member.run_start_time or member.start_time,
                )
            )
            continue

        value = model_value_text(
            member.model,
            member.llm_provider,
            member.reasoning_effort,
            member.model_alias,
        )
        if value is None:
            value = Text("default", style=_TURN_LANE_DEFAULT_STYLE)
        lanes.append(_AgentTurnLane(label=label, value=value))
    if not lanes and agent.is_agent_session_container_row:
        value = model_value_text(
            agent.model,
            agent.llm_provider,
            agent.reasoning_effort,
            agent.model_alias,
        )
        if value is None:
            value = Text("default", style=_TURN_LANE_DEFAULT_STYLE)
        lanes.append(
            _AgentTurnLane(
                label=agent_session_member_label(agent, agent_session_name), value=value
            )
        )
    return tuple(lanes)


def _turn_gutter_width(lanes: Sequence[TurnLane]) -> int:
    """Return the padded width of the widest present turn label."""
    if not lanes:
        return 0
    return max(cell_len(lane.label) for lane in lanes)


def _lane_prefix(index: int, label: str, gutter_width: int) -> Text:
    prefix = Text(end="")
    if index == 0:
        prefix.append(TURN_FIELD_LABEL, style=TURN_FIELD_LABEL_STYLE)
    else:
        prefix.append(" " * cell_len(TURN_FIELD_LABEL))
    prefix.append(label, style=_TURN_LANE_LABEL_STYLE)
    prefix.append(" " * (gutter_width - cell_len(label)))
    prefix.append(_TURN_LANE_SEPARATOR, style=_TURN_LANE_SEPARATOR_STYLE)
    return prefix


def _lane_prefix_width(gutter_width: int) -> int:
    return cell_len(TURN_FIELD_LABEL) + gutter_width + cell_len(_TURN_LANE_SEPARATOR)


def _squeeze_safe_gutter_width(
    gutter_width: int,
    *,
    own_label_width: int,
    total_width: int,
) -> int:
    """Return a gutter width that keeps ``TURN_FIELD_LABEL`` legible.

    ``gutter_width`` is shared across every lane (agent, monitor, gate) so
    their ``·`` separators stay column-aligned. Rich's ``Table.grid`` cannot
    honor a fixed-width, ``no_wrap`` column past the render's total
    available width: when the shared gutter leaves no room even for the
    label at its natural size, Rich falls back to shrinking every column
    (including the label) evenly, mangling it into an ellipsis. Drop back to
    this lane's own label width in that case — misaligned separators read
    better than a truncated ``Turns:`` prefix.
    """
    if _lane_prefix_width(gutter_width) + 1 <= total_width:
        return gutter_width
    return own_label_width


def _monitor_name_width(total_width: int, gutter_width: int) -> int:
    prefix_width = _lane_prefix_width(gutter_width)
    glyph_width = cell_len(f"{MONITOR_GLYPH} ")
    return max(1, total_width - prefix_width - glyph_width)


def _monitor_reason_payload_width(total_width: int) -> int:
    payload_prefix_width = (
        cell_len(TURN_FIELD_LABEL)
        + _TURN_CONTINUATION_INDENT
        + cell_len(REASON_GLYPH)
        + 1
    )
    return max(1, total_width - payload_prefix_width)


def _gate_glyph_style(lane: _GateTurnLane) -> str:
    if lane.gate_state in {"failed", "timeout", "lost"}:
        return _TURN_GATE_FAILED_GLYPH_STYLE
    if lane.gate_state in {"answered", "completed", "stopped"}:
        return _TURN_GATE_SETTLED_GLYPH_STYLE
    return _TURN_GATE_GLYPH_STYLE


def _gate_status_label(lane: _GateTurnLane) -> str:
    return lane.gate_state or "pending"


def _gate_deadline_label(lane: _GateTurnLane) -> str | None:
    if _gate_row_is_settled_like(lane) or lane.timeout_seconds is None:
        return None
    if lane.start_time is None:
        return None
    try:
        deadline = lane.start_time + timedelta(seconds=lane.timeout_seconds)
        remaining = max(0.0, (deadline - local_now()).total_seconds())
    except Exception:
        return None
    return f"due in {format_duration(remaining)}"


def _gate_row_is_settled_like(lane: _GateTurnLane) -> bool:
    return lane.gate_state in {
        "answered",
        "completed",
        "failed",
        "timeout",
        "stopped",
        "lost",
    }


def _gate_title_width(total_width: int, gutter_width: int) -> int:
    prefix_width = _lane_prefix_width(gutter_width)
    glyph_width = cell_len(f"{GATE_GLYPH} ")
    status_budget = 18
    return max(1, total_width - prefix_width - glyph_width - status_budget)


def _bounded_gate_title(
    title: str | None,
    *,
    total_width: int,
    gutter_width: int,
) -> str:
    normalized = normalize_context_display(title or "") or _TURN_GATE_PLACEHOLDER
    width = _gate_title_width(total_width, gutter_width)
    if cell_len(normalized) <= width:
        return normalized
    wrapped = wrap_text_by_cells(normalized, max(1, width - 1))
    return (wrapped[0] if wrapped else normalized[:width]).rstrip() + "…"


def _append_monitor_lane(
    text: Text,
    *,
    index: int,
    lane: _MonitorTurnLane,
    gutter_width: int,
    total_width: int,
) -> None:
    """Append one monitor's name, with the reason it runs beneath."""
    text.append_text(_lane_prefix(index, lane.label, gutter_width))
    text.append(MONITOR_GLYPH, style=_TURN_MONITOR_GLYPH_STYLE)
    text.append(" ")
    name = Text(lane.name.text, style=_TURN_MONITOR_NAME_STYLES[lane.name.source])
    name.truncate(_monitor_name_width(total_width, gutter_width), overflow="ellipsis")
    text.append_text(name)
    text.append("\n")
    reason = normalize_context_display(lane.reason or "")
    if not reason:
        return

    wrapped = wrap_text_by_cells(reason, _monitor_reason_payload_width(total_width))
    arrow_indent = cell_len(TURN_FIELD_LABEL) + _TURN_CONTINUATION_INDENT
    payload_indent = arrow_indent + cell_len(REASON_GLYPH) + 1
    text.append(" " * arrow_indent)
    text.append(REASON_GLYPH, style=COLOR_REASON)
    text.append(" ")
    text.append(wrapped[0], style=COLOR_REASON)
    text.append("\n")
    for line in wrapped[1:]:
        text.append(" " * payload_indent)
        text.append(line, style=COLOR_REASON)
        text.append("\n")


def _append_gate_lane(
    text: Text,
    *,
    index: int,
    lane: _GateTurnLane,
    gutter_width: int,
    total_width: int,
) -> None:
    text.append_text(_lane_prefix(index, lane.label, gutter_width))
    text.append(GATE_GLYPH, style=_gate_glyph_style(lane))
    text.append(" ")
    text.append(
        _bounded_gate_title(
            lane.title,
            total_width=total_width,
            gutter_width=gutter_width,
        ),
        style=_TURN_GATE_TITLE_STYLE,
    )
    text.append(" · ", style=_TURN_LANE_SEPARATOR_STYLE)
    text.append(_gate_status_label(lane), style=_TURN_GATE_STATE_STYLE)
    deadline = _gate_deadline_label(lane)
    if deadline:
        text.append(f" {deadline}", style=_TURN_GATE_DEADLINE_STYLE)
    text.append("\n")


def _append_agent_lane(
    text: Text,
    *,
    index: int,
    lane: _AgentTurnLane,
    gutter_width: int,
) -> None:
    text.append_text(_lane_prefix(index, lane.label, gutter_width))
    text.append_text(lane.value)
    text.append("\n")


def _logical_turn_text(
    lanes: Sequence[TurnLane],
    *,
    hidden_count: int,
    total_width: int,
) -> Text:
    gutter_width = _turn_gutter_width(lanes)
    text = Text(end="")
    for index, lane in enumerate(lanes):
        if isinstance(lane, _AgentTurnLane):
            _append_agent_lane(
                text,
                index=index,
                lane=lane,
                gutter_width=gutter_width,
            )
        elif isinstance(lane, _MonitorTurnLane):
            _append_monitor_lane(
                text,
                index=index,
                lane=lane,
                gutter_width=gutter_width,
                total_width=total_width,
            )
        else:
            _append_gate_lane(
                text,
                index=index,
                lane=lane,
                gutter_width=gutter_width,
                total_width=total_width,
            )
    if hidden_count > 0:
        text.append(" " * cell_len(TURN_FIELD_LABEL))
        text.append(
            f"… +{hidden_count} more turns (see SESSION TURNS)",
            style=_TURN_LANE_TAIL_STYLE,
        )
        text.append("\n")
    return text


@dataclass(slots=True)
class ResponsiveTurnSection:
    """Per-turn agent_session lanes that wrap beneath aligned turn metadata."""

    lanes: tuple[TurnLane, ...]
    hidden_count: int = 0

    @property
    def logical_text(self) -> Text:
        """Return the styled turn block used for inspection."""
        return _logical_turn_text(
            self.lanes,
            hidden_count=self.hidden_count,
            total_width=PROMPT_PANEL_LINE_CELL_LIMIT,
        )

    def __rich_console__(
        self,
        console: Console,
        options: ConsoleOptions,
    ) -> RenderResult:
        gutter_width = _turn_gutter_width(self.lanes)
        for index, lane in enumerate(self.lanes):
            if isinstance(lane, _MonitorTurnLane):
                text = Text(end="")
                _append_monitor_lane(
                    text,
                    index=index,
                    lane=lane,
                    gutter_width=gutter_width,
                    total_width=options.max_width,
                )
                yield text
                continue
            if isinstance(lane, _GateTurnLane):
                text = Text(end="")
                _append_gate_lane(
                    text,
                    index=index,
                    lane=lane,
                    gutter_width=gutter_width,
                    total_width=options.max_width,
                )
                yield text
                continue

            value = lane.value.copy()
            value.overflow = "fold"
            value.no_wrap = False
            row_gutter_width = _squeeze_safe_gutter_width(
                gutter_width,
                own_label_width=cell_len(lane.label),
                total_width=options.max_width,
            )
            table = Table.grid(padding=0)
            table.add_column(width=cell_len(TURN_FIELD_LABEL), no_wrap=True)
            table.add_column(
                width=row_gutter_width + cell_len(_TURN_LANE_SEPARATOR),
                no_wrap=True,
            )
            table.add_column(overflow="fold")
            label_text = (
                Text(TURN_FIELD_LABEL, style=TURN_FIELD_LABEL_STYLE)
                if index == 0
                else Text()
            )
            gutter_text = Text()
            gutter_text.append(lane.label, style=_TURN_LANE_LABEL_STYLE)
            gutter_text.append(" " * (row_gutter_width - cell_len(lane.label)))
            gutter_text.append(
                _TURN_LANE_SEPARATOR,
                style=_TURN_LANE_SEPARATOR_STYLE,
            )
            table.add_row(label_text, gutter_text, value)
            yield from console.render(table, options)
        if self.hidden_count > 0:
            table = Table.grid(padding=0)
            table.add_column(width=cell_len(TURN_FIELD_LABEL), no_wrap=True)
            table.add_column(
                width=gutter_width + cell_len(_TURN_LANE_SEPARATOR),
                no_wrap=True,
            )
            table.add_column(overflow="fold")
            tail = Text(
                f"… +{self.hidden_count} more turns (see SESSION TURNS)",
                style=_TURN_LANE_TAIL_STYLE,
            )
            table.add_row(Text(), Text(), tail)
            yield from console.render(table, options)


__all__ = [
    "TURN_FIELD_LABEL",
    "TURN_LANE_LIMIT",
    "TURN_SECTION_ID",
    "LEGACY_TURN_SECTION_ID",
    "ResponsiveTurnSection",
    "TurnLane",
    "build_agent_session_turn_lanes",
]
