"""One responsive block that says what a monitor is doing, why, and what follows.

The block answers a reader's questions in order: what it is, why it runs, what
is happening now, what comes next, and what exactly is running. Everything
else a monitor records waits in a **Details** group at the higher fold levels.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, RenderResult
from rich.style import Style
from rich.syntax import Syntax
from rich.text import Span, Text

from sase.ace.hooks.timestamps import format_duration
from sase.core import time as core_time
from sase.monitor.naming import short_monitor_id
from sase.monitor.presentation import (
    MonitorName,
    MonitorSentence,
    MonitorTone,
    monitor_evidence_summary,
    monitor_followup_story,
    monitor_name,
    monitor_progress_sentence,
)
from sase.monitor_state import (
    MONITOR_HELD_STATE,
    MONITOR_STATE_BUCKETS,
    NOT_ADOPTED_COLOR,
    NOT_ADOPTED_GLYPH,
    NOT_ADOPTED_STATUS,
    monitor_state_is_terminal,
)
from sase.monitor_status import (
    effective_monitor_status,
    monitor_status_glyph,
    monitor_status_pair,
    monitor_status_style,
)

from ...models._session_turn_detail import turn_detail_state
from ...models.agent import Agent
from ...models.agent_time import format_compact_duration
from ...util.lazy_syntax import exceeds_syntax_highlight_cap
from ._agent_context_common import (
    COLOR_EMPTY,
    COLOR_REASON,
    COLOR_SUMMARY,
    more_lines_text,
)
from ._agent_monitor_section import MonitorTextAnnotator

_LABEL_WIDTH = 11
_DETAIL_LABEL_WIDTH = 16
#: Below this many value cells, labels move to their own line.
_MIN_VALUE_WIDTH = 20
_STACKED_INDENT = 4
#: The shortest command preview worth keeping beside its status.
_MIN_NAME_WIDTH = 8
_NEXT_ACTION_PREVIEW_LINES = 3
_COMMAND_PREVIEW_LINES = 4
_NEAR_LIMIT_RATIO = 0.8

_COLOR_WARNING = "bold #FFAF00"
_TONE_STYLES: dict[MonitorTone, str] = {
    "neutral": COLOR_REASON,
    "active": "cyan",
    "warning": _COLOR_WARNING,
    "success": "green",
    "failure": "bold red",
}
_RUNNING_GLYPH = "●"
_STAGED_GLYPH = "○"


@dataclass(frozen=True, slots=True)
class _Part:
    """One run of a row's value, optionally previewed to a few wrapped lines."""

    text: Text
    preview_lines: int | None = None
    #: Free-form text whose file paths hint mode numbers.
    annotated: bool = False


@dataclass(frozen=True, slots=True)
class _Row:
    label: str
    parts: tuple[_Part, ...]


def _row(label: str, value: str | Text, style: str = COLOR_REASON) -> _Row:
    text = value if isinstance(value, Text) else Text(value, style=style)
    return _Row(label, (_Part(text),))


def _field_label(label: str, width: int = _LABEL_WIDTH) -> str:
    """Return *label* padded to the shared monitor label column."""
    return f"  {label:<{width - 2}}"


class _MonitorStory:
    """A monitor's rows, reflowed under their values at any width.

    ``plain`` and ``spans`` hold the complete text of every shown row, so
    inspection never depends on a width or on how much a preview hides.
    """

    __slots__ = ("_command", "_details", "_expanded", "_name", "_rows", "_status")

    def __init__(
        self,
        *,
        name: MonitorName,
        status: Text,
        rows: tuple[_Row, ...],
        command: _Row | None,
        details: tuple[_Row, ...],
        expanded: bool,
    ) -> None:
        self._name = name
        self._status = status
        #: Rows in display order. ``None`` marks where the command row goes.
        self._rows = rows
        self._command = command
        self._details = details
        self._expanded = expanded

    @property
    def sase_layout_token(self) -> tuple[object, ...]:
        """Return the state that changes the layout but not ``plain``."""
        return (self._expanded, self._name.source, self._name.is_whole_command)

    @property
    def logical_text(self) -> Text:
        """Return every shown row in full, without wrapping."""
        text = Text(end="")
        text.append_text(self._headline())
        text.append("\n\n")
        for row in self._visible_rows(self._name.is_whole_command):
            _append_logical_row(text, row, _LABEL_WIDTH)
        if self._expanded and self._details:
            _append_details_heading(text)
            for row in self._details:
                _append_logical_row(text, row, _DETAIL_LABEL_WIDTH)
            text.append("\n")
        return text

    @property
    def plain(self) -> str:
        """Return the complete logical text."""
        return self.logical_text.plain

    @property
    def spans(self) -> list[Span]:
        """Return the spans of the complete logical text."""
        return self.logical_text.spans

    @property
    def end(self) -> str:
        """Return the ending after the block, which supplies its own newline."""
        return ""

    def annotated_text(self, annotate: MonitorTextAnnotator) -> Text:
        """Return the expanded block as one ``Text`` with numbered paths.

        *annotate* sees the free-form values in display order, so hint numbers
        rise down the page. The command row always shows here: its headline
        copy carries no hints.
        """
        text = Text(end="")
        text.append_text(self._headline())
        text.append("\n\n")
        for row in self._visible_rows(False):
            _append_logical_row(text, row, _LABEL_WIDTH, annotate)
        if self._details:
            _append_details_heading(text)
            for row in self._details:
                _append_logical_row(text, row, _DETAIL_LABEL_WIDTH, annotate)
            text.append("\n")
        return text

    def __rich_console__(
        self,
        console: Console,
        options: ConsoleOptions,
    ) -> RenderResult:
        width = max(1, options.max_width)
        lines, whole_command = self._headline_lines(console, width)
        lines.append(Text())
        for row in self._visible_rows(whole_command):
            lines.extend(
                _wrapped_row(console, row, width, _LABEL_WIDTH, full=self._expanded)
            )
        if self._expanded and self._details:
            lines.extend((Text(), Text("  Details", style=COLOR_SUMMARY)))
            for row in self._details:
                lines.extend(
                    _wrapped_row(console, row, width, _DETAIL_LABEL_WIDTH, full=True)
                )
            lines.append(Text())
        yield _joined_lines(lines)

    def _visible_rows(self, headline_has_command: bool) -> Iterable[_Row]:
        for row in self._rows:
            if row is self._command and headline_has_command:
                continue
            yield row

    def _headline(self) -> Text:
        """Return the complete name and status on one logical line."""
        text = Text("  ")
        text.append(self._name.text, style="bold")
        text.append("  ")
        text.append_text(self._status)
        return text

    def _headline_lines(self, console: Console, width: int) -> tuple[list[Text], bool]:
        """Return the headline at *width*, and whether it shows the whole command.

        A command preview gives way so that the status stays beside it. An
        authored label is never cut: the status moves below it instead.
        """
        line = self._headline()
        if cell_len(line.plain) <= width:
            return [line], self._name.is_whole_command
        name = Text(self._name.text, style="bold")
        room = width - 4 - cell_len(self._status.plain)
        if self._name.source == "command" and room >= _MIN_NAME_WIDTH:
            name.truncate(room, overflow="ellipsis")
            shortened = Text("  ").append_text(name)
            shortened.append("  ")
            return [shortened.append_text(self._status)], False
        indent = " " * min(2, width - 1)
        lines: list[Text] = []
        for value in (name, self._status):
            for part in value.wrap(console, width - len(indent), overflow="fold"):
                part.rstrip()
                lines.append(Text(indent).append_text(part))
        return lines, self._name.is_whole_command


class MonitorField:
    """One monitor row outside the story, wrapped in the same columns."""

    __slots__ = ("_row",)

    def __init__(self, label: str, value: Text) -> None:
        self._row = _row(label, value)

    @property
    def logical_text(self) -> Text:
        """Return the row without wrapping."""
        text = Text(end="")
        _append_logical_row(text, self._row, _LABEL_WIDTH)
        return text

    @property
    def plain(self) -> str:
        """Return the complete logical text."""
        return self.logical_text.plain

    @property
    def spans(self) -> list[Span]:
        """Return the spans of the complete logical text."""
        return self.logical_text.spans

    @property
    def end(self) -> str:
        """Return the ending after the row, which supplies its own newline."""
        return ""

    def __rich_console__(
        self,
        console: Console,
        options: ConsoleOptions,
    ) -> RenderResult:
        width = max(1, options.max_width)
        yield _joined_lines(
            _wrapped_row(console, self._row, width, _LABEL_WIDTH, full=True)
        )


def _joined_lines(lines: list[Text]) -> Text:
    """Join lines that are already wrapped, so that Rich leaves them alone."""
    body = Text("\n").join(lines)
    body.no_wrap = True
    body.overflow = "ignore"
    body.end = "\n"
    return body


def _append_details_heading(text: Text) -> None:
    text.append("\n  Details\n", style=COLOR_SUMMARY)


def _append_logical_row(
    text: Text,
    row: _Row,
    label_width: int,
    annotate: MonitorTextAnnotator | None = None,
) -> None:
    text.append(_field_label(row.label, label_width), style=COLOR_SUMMARY)
    for part in row.parts:
        value = part.text
        if annotate is not None and part.annotated:
            value = annotate(value)
        text.append_text(value)
        if not text.plain.endswith("\n"):
            text.append("\n")


def _wrapped_row(
    console: Console,
    row: _Row,
    width: int,
    label_width: int,
    *,
    full: bool,
) -> list[Text]:
    """Wrap one row so that every value line starts in the value column."""
    stacked = width - label_width < _MIN_VALUE_WIDTH
    indent = min(_STACKED_INDENT, max(0, width - 1)) if stacked else label_width
    value_width = max(1, width - indent)
    values: list[Text] = []
    for part in row.parts:
        wrapped = list(part.text.wrap(console, value_width, overflow="fold"))
        limit = part.preview_lines
        if not full and limit is not None and len(wrapped) > limit:
            hidden = len(wrapped) - limit
            wrapped = wrapped[:limit]
            while len(wrapped) > 1 and not wrapped[-1].plain.strip():
                wrapped.pop()
                hidden += 1
            wrapped.extend(
                more_lines_text(hidden).wrap(console, value_width, overflow="fold")
            )
        values.extend(wrapped)
    label = Text(_field_label(row.label, label_width), style=COLOR_SUMMARY)
    lines: list[Text] = []
    if stacked:
        label.rstrip()
        label.truncate(width)
        lines.append(label)
    for index, value in enumerate(values):
        line = Text(end="")
        if index == 0 and not stacked:
            line.append_text(label)
        else:
            line.append(" " * indent)
        value.rstrip()
        line.append_text(value)
        lines.append(line)
    return lines


@lru_cache(maxsize=64)
def _highlighted_command(command: str) -> Text:
    """Highlight *command* as shell, keeping the panel's own background."""
    if exceeds_syntax_highlight_cap(command, "bash"):
        return Text(command)
    source = Syntax(command, "bash", theme="monokai").highlight(command)
    text = Text(source.plain.rstrip("\n"))
    for span in source.spans:
        if isinstance(span.style, Style):
            style = Style(
                color=span.style.color,
                bold=span.style.bold,
                italic=span.style.italic,
                underline=span.style.underline,
            )
            text.stylize(style, span.start, min(span.end, len(text)))
    return text


def _monitor_status_text(agent: Agent) -> Text:
    """Return the glyph and status word in the pair's accent."""
    state = agent.monitor_state
    if state == MONITOR_HELD_STATE:
        return Text(
            f"{NOT_ADOPTED_GLYPH} {NOT_ADOPTED_STATUS}",
            style=f"bold {NOT_ADOPTED_COLOR}",
        )
    pair = monitor_status_pair(agent.monitor_start_status, agent.monitor_stop_status)
    word = effective_monitor_status(pair, monitor_state=state, settled=False)
    if state not in MONITOR_STATE_BUCKETS:
        return Text(word, style="dim")
    glyph = {"running": _RUNNING_GLYPH, "staged": _STAGED_GLYPH}.get(
        state or ""
    ) or monitor_status_glyph(state)
    return Text(
        f"{glyph} {word}" if glyph else word,
        style=monitor_status_style(pair, monitor_state=state),
    )


def monitor_display_name(agent: Agent) -> MonitorName:
    """Name one monitor for its headline and its session turn lane."""
    return monitor_name(
        agent.monitor_label,
        agent.monitor_command,
        fallback=agent.agent_name
        or (short_monitor_id(agent.monitor_id) if agent.monitor_id else "monitor"),
    )


def _positive(seconds: float | None) -> float | None:
    return seconds if seconds is not None and seconds > 0 else None


def _duration(seconds: float | None) -> str | None:
    return None if seconds is None else format_compact_duration(seconds)


def _progress(agent: Agent) -> MonitorSentence:
    """Phrase the run from the monitor's own start, stop, and limits."""
    state = agent.monitor_state
    now = core_time.parse_local(core_time.local_now())
    started = core_time.parse_local(agent.run_start_time)
    settled = monitor_state_is_terminal(state)
    if settled and started is None:
        started = core_time.parse_local(agent.start_time)
    ended = core_time.parse_local(agent.stop_time) if settled else now
    elapsed = (
        max(0.0, ended.timestamp() - started.timestamp())
        if started is not None and ended is not None
        else None
    )
    limit = _positive(agent.monitor_timeout_seconds)
    return monitor_progress_sentence(
        monitor_state=state,
        elapsed=_duration(elapsed),
        limit=_duration(limit),
        idle_limit=_duration(_positive(agent.monitor_idle_timeout_seconds)),
        deadline=_deadline_label(started, limit, now),
        near_limit=(
            elapsed is not None
            and limit is not None
            and elapsed >= limit * _NEAR_LIMIT_RATIO
        ),
        exit_code=agent.monitor_exit_code,
        profile=agent.monitor_profile,
    )


def _deadline_label(
    started: datetime | None, limit: float | None, now: datetime | None
) -> str | None:
    """Return the clock time of the limit, with a date when it is not today."""
    if started is None or limit is None:
        return None
    try:
        deadline = datetime.fromtimestamp(
            started.timestamp() + limit, tz=core_time.get_timezone()
        )
    except (OverflowError, OSError, ValueError):
        return None
    same_day = now is not None and deadline.date() == now.date()
    return f"{deadline:%H:%M}" if same_day else f"{deadline:%b %-d %H:%M}"


def _sentence_text(sentence: MonitorSentence) -> Text:
    return Text(sentence.text, style=_TONE_STYLES[sentence.tone])


def _then_row(agent: Agent) -> tuple[_Row, bool]:
    """Return the follow-up row, and whether it shows the recorded action."""
    story = monitor_followup_story(
        monitor_state=agent.monitor_state,
        settling=agent.monitor_settling,
        profile=agent.monitor_profile,
        policy_digest=agent.monitor_policy_digest,
        next_action=agent.monitor_next_action,
        next_model=agent.monitor_next_model,
        completion_ref=agent.monitor_completion_ref,
        followup_agent=agent.monitor_followup_agent,
        followup_outcome=agent.monitor_followup_outcome,
        followup_error=agent.monitor_followup_error,
        followup_degraded_reason=agent.monitor_followup_degraded_reason,
        host_completion_status=agent.monitor_host_completion_status,
        host_completion_message=agent.monitor_host_completion_message,
    )
    parts = [_Part(_sentence_text(story.sentence))]
    action = (agent.monitor_next_action or "").strip()
    shows_action = bool(action) and story.instructions_label is not None
    if shows_action:
        if story.instructions_label:
            parts.append(_Part(Text(story.instructions_label, style=COLOR_SUMMARY)))
        parts.append(
            _Part(
                Text(action, style=COLOR_REASON),
                preview_lines=_NEXT_ACTION_PREVIEW_LINES,
                annotated=True,
            )
        )
    return _Row("Then", tuple(parts)), shows_action


def _status_pair_text(agent: Agent) -> Text:
    """Return ``start → stop`` with the effective half in its accent."""
    pair = monitor_status_pair(agent.monitor_start_status, agent.monitor_stop_status)
    style = monitor_status_style(pair, monitor_state=agent.monitor_state)
    effective = effective_monitor_status(
        pair, monitor_state=agent.monitor_state, settled=False
    )
    text = Text()
    if pair.start == pair.stop:
        text.append(pair.start, style=style)
        return text
    text.append(pair.start, style=style if effective == pair.start else "dim")
    text.append(" → ", style="dim")
    text.append(pair.stop, style=style if effective == pair.stop else "dim")
    return text


def _detail_rows(
    agent: Agent,
    *,
    shows_action: bool,
    tool_run_row: Text | None,
    wrapper_notice: str | None,
) -> tuple[_Row, ...]:
    """Return every recorded fact that the main rows do not state."""
    rows = [_row("Status:", _status_pair_text(agent))]
    state = Text(agent.monitor_state or "unknown", style=COLOR_REASON)
    if agent.monitor_exit_code is not None:
        state.append(
            f"  (exit {agent.monitor_exit_code})",
            style="dim" if agent.monitor_exit_code == 0 else "bold red",
        )
    rows.append(_row("State:", state))
    if tool_run_row is not None:
        rows.append(_row("Tool run:", tool_run_row))
    if wrapper_notice:
        rows.append(_row("Wrapper:", wrapper_notice))
    timeout = agent.monitor_timeout_seconds
    idle = agent.monitor_idle_timeout_seconds
    action = (agent.monitor_next_action or "").strip()
    if action and not shows_action:
        rows.append(
            _Row(
                "Next action:",
                (_Part(Text(action, style=COLOR_REASON), annotated=True),),
            )
        )
    for label, value, style in (
        ("Timeout:", format_duration(timeout) if timeout else None, COLOR_REASON),
        (
            "Idle timeout:",
            f"{format_duration(idle)} without output" if idle else None,
            COLOR_REASON,
        ),
        ("Next model:", agent.monitor_next_model, COLOR_REASON),
        ("Next output:", agent.monitor_next_output, COLOR_REASON),
        (
            "Evidence:",
            monitor_evidence_summary(
                next_output=agent.monitor_next_output,
                output_truncated=agent.monitor_output_truncated,
                diagnostic_manifest_ref=agent.monitor_diagnostic_manifest_ref,
                retained_log_ref=agent.monitor_retained_log_ref,
                monitor_result_ref=agent.continuation_monitor_result_ref,
                checkpoint_ref=agent.continuation_checkpoint_ref,
            ),
            COLOR_REASON,
        ),
        ("Cwd:", agent.monitor_cwd, COLOR_REASON),
        ("Profile:", agent.monitor_profile, COLOR_REASON),
        ("Policy:", agent.monitor_policy_digest, COLOR_REASON),
        ("Completion:", agent.monitor_completion_ref, COLOR_REASON),
        ("Monitor id:", agent.monitor_id, COLOR_REASON),
        ("Follow-up:", agent.monitor_followup_error, _COLOR_WARNING),
        ("Degraded:", agent.monitor_followup_degraded_reason, _COLOR_WARNING),
        ("Host final:", agent.monitor_host_completion_status, COLOR_REASON),
        ("Host reason:", agent.monitor_host_completion_reason, COLOR_REASON),
        ("Diagnostics:", agent.monitor_diagnostic_manifest_ref, COLOR_REASON),
        ("Retained log:", agent.monitor_retained_log_ref, COLOR_REASON),
        ("Result ref:", agent.continuation_monitor_result_ref, COLOR_REASON),
        ("Checkpoint:", agent.continuation_checkpoint_ref, COLOR_REASON),
        ("Node ref:", agent.continuation_node_ref, COLOR_REASON),
        ("Manifest:", agent.continuation_manifest_ref, COLOR_REASON),
        ("Budget:", agent.monitor_budget_decision_path, COLOR_REASON),
        ("Saved prompt:", agent.monitor_followup_prompt_path, COLOR_REASON),
    ):
        if value:
            rows.append(_row(label, value, style))
    return tuple(rows)


def monitor_id_text(agent: Agent) -> Text | None:
    """Return the short id and the command that follows this monitor.

    Only where the detail is local or gone: another machine's monitor cannot be
    shown from here, and a loading block is about to be replaced.
    """
    if not agent.monitor_id or turn_detail_state(agent) in {"remote", "loading"}:
        return None
    short = short_monitor_id(agent.monitor_id)
    return Text(f"{short} · sase monitor show {short} --follow", style=COLOR_SUMMARY)


def build_monitor_story(
    agent: Agent,
    *,
    expanded: bool,
    include_id: bool = True,
    tool_run_row: Text | None = None,
    wrapper_notice: str | None = None,
) -> _MonitorStory:
    """Build the story of one monitor row from the facts it holds in memory.

    Pass a display row that already carries its detail. When the detail is not
    there, the block says so rather than reporting that nothing was recorded.
    """
    availability = turn_detail_state(agent)
    settled = monitor_state_is_terminal(agent.monitor_state)
    progress = _row("Result" if settled else "Now", _sentence_text(_progress(agent)))
    command: _Row | None = None
    if agent.monitor_command and agent.monitor_command.strip():
        command = _Row(
            "Command",
            (
                _Part(
                    _highlighted_command(agent.monitor_command.strip()),
                    preview_lines=_COMMAND_PREVIEW_LINES,
                    annotated=True,
                ),
            ),
        )
    id_text = monitor_id_text(agent) if include_id else None
    id_row = None if id_text is None else _row("Id", id_text)

    rows: list[_Row | None]
    details: tuple[_Row, ...] = ()
    if availability == "loaded":
        reason = " ".join((agent.monitor_reason or "").split())
        then, shows_action = _then_row(agent)
        rows = [
            _row("Why", reason)
            if reason
            else _row("Why", "No reason recorded", COLOR_EMPTY),
            progress,
            then,
            command,
            id_row,
        ]
        details = _detail_rows(
            agent,
            shows_action=shows_action,
            tool_run_row=tool_run_row,
            wrapper_notice=wrapper_notice,
        )
    elif availability == "remote":
        machine = agent.fleet_origin_alias or "the other machine"
        rows = [
            progress,
            command,
            _row("", f"Details are on {machine}", COLOR_EMPTY),
        ]
    elif availability == "loading":
        command = None
        rows = [progress, _row("", "Loading details…", COLOR_EMPTY)]
    else:
        command = None
        rows = [
            progress,
            _row("", "Details unavailable here", COLOR_EMPTY),
            id_row,
        ]
    return _MonitorStory(
        name=monitor_display_name(agent),
        status=_monitor_status_text(agent),
        rows=tuple(row for row in rows if row is not None),
        command=command,
        details=details,
        expanded=expanded,
    )


__all__ = [
    "MonitorField",
    "build_monitor_story",
    "monitor_display_name",
    "monitor_id_text",
]
