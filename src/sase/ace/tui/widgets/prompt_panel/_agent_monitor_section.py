"""MONITOR detail section rendering for the agent prompt panel."""

from __future__ import annotations

from collections.abc import Callable

from rich.text import Text

from sase.monitor.unwrapped_log import split_unwrapped_log_line
from sase.monitor_state import (
    MONITOR_GLYPH,
    MONITOR_GLYPH_COLOR,
    monitor_state_is_terminal,
)

from ...models.agent import Agent
from ...models.fold_scale import (
    AGENT_FOLD_SCALE,
    FoldScale,
    effective_fold_level,
    fold_scale_position,
)
from ...models.fold_state import FoldLevel
from ...util.axe_log_renderer import render_axe_output
from ._agent_context_common import COLOR_EMPTY, COLOR_SUMMARY
from ._agent_display_content import get_phase_label, render_phase_divider
from ._fold_language import append_fold_section_heading
from ._helpers import append_section_heading

MONITOR_SECTION_ID = "monitor"
_COLOR_HEADER = "bold #D7AF5F underline"

MonitorTextAnnotator = Callable[[str | Text], Text]


def _monitor_output_source_id(agent: Agent) -> str:
    """Return the shared ``render_axe_output`` cache slot for ``agent``."""
    return f"monitor:{agent.monitor_id or agent.identity}"


def _captured_output(agent: Agent) -> tuple[str | None, str]:
    """Return SASE's own wrapper notice and the command's output, split apart.

    The log keeps the notice. A row on another machine has no log here, and a
    lookup by its paths could find an unrelated local file.
    """
    if agent.fleet_origin_alias:
        return None, ""
    notice, output = split_unwrapped_log_line(agent.get_live_reply_content() or "")
    return notice, output


def _is_expanded(level: FoldLevel, scale: FoldScale) -> bool:
    """Return whether *level* is past the first position of its own scale.

    The same level can mean either: ``EXPANDED`` opens a session's scale but is
    already the second position of a monitor row's.
    """
    position, _size = fold_scale_position(level, scale)
    return position > 1


def build_monitor_section(
    agent: Agent,
    *,
    panel_level: FoldLevel = FoldLevel.COLLAPSED,
    scale: FoldScale = AGENT_FOLD_SCALE,
    annotate: MonitorTextAnnotator | None = None,
    tool_run_row: Text | None = None,
) -> list[object]:
    """Return the MONITOR section renderables: the heading, then the story.

    With *annotate* the story is one expanded ``Text`` whose paths are
    numbered; otherwise it is a responsive block that follows the fold level.
    """
    # Use-site import: the story and its sentences stay out of the TUI startup
    # closure (see test_tui_app_import_stays_under_startup_budget).
    from ._agent_monitor_story import build_monitor_story

    level = effective_fold_level(panel_level, scale)
    heading = Text(end="")
    append_fold_section_heading(
        heading,
        "MONITOR TURN",
        section_id=MONITOR_SECTION_ID,
        level=level,
        scale=scale,
        style=_COLOR_HEADER,
    )
    heading.append("\n")
    notice, _output = _captured_output(agent)
    story = build_monitor_story(
        agent,
        expanded=_is_expanded(level, scale),
        tool_run_row=tool_run_row,
        wrapper_notice=notice,
    )
    return [heading, story if annotate is None else story.annotated_text(annotate)]


def build_monitor_output(
    agent: Agent,
    *,
    heading: bool = True,
    annotate: MonitorTextAnnotator | None = None,
) -> list[object]:
    """Return the captured-output block for a monitor row or agent_session phase."""
    _notice, output = _captured_output(agent)
    return _output_block(agent, output, heading=heading, annotate=annotate)


def _output_block(
    agent: Agent,
    output: str,
    *,
    heading: bool,
    annotate: MonitorTextAnnotator | None,
) -> list[object]:
    empty = not output.strip()
    if heading:
        header = Text()
        append_section_heading(header, "OUTPUT")
        if empty:
            header.append(f"{_empty_output_text(agent)}\n", style=COLOR_EMPTY)
            return [header]
    elif empty:
        value = Text(_empty_output_text(agent), style=COLOR_EMPTY)
        return [_field("Output", value, annotated=annotate is not None)]
    else:
        header = Text(end="")
        header.append("  Output\n", style=COLOR_SUMMARY)

    parts: list[object] = [header]
    if agent.monitor_output_truncated:
        parts.append(
            Text(
                "… output truncated (head + tail retained) …\n",
                style="yellow",
            )
        )
    body: object = render_axe_output(
        _monitor_output_source_id(agent),
        output,
        "ansi",
    )
    if annotate is not None:
        # Annotators drop the ending that separates the log from what follows.
        annotated = annotate(body if isinstance(body, Text) else str(body))
        if not annotated.plain.endswith("\n"):
            annotated.append("\n")
        annotated.end = ""
        body = annotated
    parts.append(body)
    return parts


def _field(label: str, value: Text, *, annotated: bool) -> object:
    from ._agent_monitor_story import MonitorField

    field = MonitorField(label, value)
    return field.logical_text if annotated else field


def _empty_output_text(agent: Agent) -> str:
    if agent.fleet_origin_alias:
        return f"Output is on {agent.fleet_origin_alias}"
    if monitor_state_is_terminal(agent.monitor_state):
        return "No output."
    return "No output yet."


def build_monitor_phase(
    agent: Agent,
    *,
    panel_level: FoldLevel = FoldLevel.COLLAPSED,
    scale: FoldScale = AGENT_FOLD_SCALE,
    annotate: MonitorTextAnnotator | None = None,
    block_id: str | None = None,
) -> list[object]:
    """Return the agent_session-facing MONITOR phase: divider, story, log, and id."""
    # Use-site import: the story and its sentences stay out of the TUI startup
    # closure (see test_tui_app_import_stays_under_startup_budget).
    from ._agent_monitor_story import build_monitor_story, monitor_id_text

    notice, output = _captured_output(agent)
    story = build_monitor_story(
        agent,
        expanded=_is_expanded(panel_level, scale),
        include_id=False,
        wrapper_notice=notice,
    )
    parts: list[object] = [
        render_phase_divider(
            get_phase_label(agent),
            agent.run_start_time or agent.start_time,
            accent=MONITOR_GLYPH_COLOR,
            glyph=MONITOR_GLYPH,
            block_id=block_id,
        ),
        story if annotate is None else story.annotated_text(annotate),
        *_output_block(agent, output, heading=False, annotate=annotate),
    ]
    id_text = monitor_id_text(agent)
    if id_text is not None:
        parts.append(_field("Id", id_text, annotated=annotate is not None))
    return parts


def monitor_phase_text(
    agent: Agent,
    *,
    annotate: MonitorTextAnnotator,
    block_id: str | None = None,
) -> Text:
    """Flatten ``build_monitor_phase`` into one ``Text`` for hint-mode append."""
    result = Text(end="")
    for part in build_monitor_phase(agent, annotate=annotate, block_id=block_id):
        if not isinstance(part, Text):
            raise TypeError(
                "monitor_phase_text requires annotate so every part is Text, "
                f"got {type(part).__name__}"
            )
        result.append_text(part)
    if not result.plain.endswith("\n"):
        # Multi-part rendering separates phases per renderable; the flattened
        # single Text must carry its own trailing boundary instead.
        result.append("\n")
    return result


__all__ = [
    "MONITOR_SECTION_ID",
    "MonitorTextAnnotator",
    "build_monitor_output",
    "build_monitor_phase",
    "build_monitor_section",
    "monitor_phase_text",
]
