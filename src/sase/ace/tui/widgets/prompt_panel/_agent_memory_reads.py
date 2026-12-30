"""Agent-specific MEMORY context section helpers for the prompt panel header."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING

from rich.console import Console, ConsoleOptions, RenderResult
from rich.text import Text

from sase.ace.tui.memory_project_chip import memory_project_chip
from sase.memory.memory_read_report import (
    MemoryReadReportSpec,
    memory_read_report_path,
)
from sase.memory.read_log import is_foreign_memory_read

from ._agent_display_state import HeaderHintState
from ._agent_context_common import (
    COLOR_EMPTY,
    COLOR_FRONTMATTER,
    COLOR_MEMORY_GLYPH,
    COLOR_MEMORY_PRIMARY,
    COLOR_MEMORY_SUBHEADER,
    COLOR_TRUNCATION,
    FRONTMATTER_MARKER,
    MEMORY_GLYPH,
    REASON_LINE_CELL_LIMIT,
    append_context_lane_header,
    append_context_reason,
    append_lane_row,
    count_phrase,
    format_local_hhmm,
    format_local_hhmmss,
    normalize_context_display,
    truncate_display,
)
from ._agent_memory_versions import (
    LAUNCH_GLYPH,
    MemoryLaunchRow,
    MemoryVersionChip,
    MemoryVersionPin,
)

if TYPE_CHECKING:
    from sase.ace.tui.memory_reads import MemoryReadDisplayEvent

MAX_VISIBLE_READS = 5
PATH_LIMIT = 64

__all__ = [
    "MAX_VISIBLE_READS",
    "PATH_LIMIT",
    "ResponsiveMemoryReadsSection",
    "append_agent_memory_reads_section",
    "append_context_reason",
    "format_local_hhmm",
    "format_local_hhmmss",
    "normalize_context_display",
    "register_memory_read_report_hint",
    "truncate_display",
]


def register_memory_read_report_hint(
    item: MemoryReadDisplayEvent,
    *,
    hint_state: HeaderHintState | None,
    version_pin: MemoryVersionPin | None = None,
) -> str | None:
    """Register a raw memory path or deferred read report and return the marker."""
    event = item.event
    if hint_state is None:
        return None
    if event.resolved_path:
        target_path = event.resolved_path
        report_spec = None
    elif event.schema_version >= 2 and event.selectors:
        target_path = memory_read_report_path(event)
        report_spec = MemoryReadReportSpec(
            event=event,
            agent_label=item.agent_label,
            report_path=target_path,
        )
    else:
        return None

    hint_number = hint_state.hint_counter
    hint_state.hint_counter += 1
    hint_state.hint_mappings[hint_number] = target_path
    if report_spec is not None:
        hint_state.memory_reports[target_path] = report_spec
    if version_pin is not None:
        hint_state.memory_version_pins[hint_number] = version_pin
    return f"[{hint_number}]"


def _register_memory_version_pin(
    pin: MemoryVersionPin,
    *,
    hint_state: HeaderHintState | None,
    fallback_path: str,
) -> str | None:
    """Register a version-pinned memory hint and return its marker."""
    if hint_state is None:
        return None
    hint_number = hint_state.hint_counter
    hint_state.hint_counter += 1
    hint_state.hint_mappings[hint_number] = fallback_path
    hint_state.memory_version_pins[hint_number] = pin
    return f"[{hint_number}]"


@dataclass(frozen=True)
class _MemoryRow:
    prefix: Text
    selector: str
    suffix: Text
    reason: str
    indent: int
    project: Text | None

    def render(self, width: int | None = None) -> Text:
        row = self.prefix.copy()
        reason_limit = REASON_LINE_CELL_LIMIT
        if self.project is None:
            row.append(
                truncate_display(self.selector, PATH_LIMIT), style=COLOR_MEMORY_PRIMARY
            )
        else:
            row.append_text(self.project)
            row.append("  ")
            selector = Text(
                normalize_context_display(self.selector), style=COLOR_MEMORY_PRIMARY
            )
            available = PATH_LIMIT - self.project.cell_len - 2
            if width is not None:
                reason_limit = min(reason_limit, width)
                remaining = width - row.cell_len
                # Wrap trailing metadata before reducing a short name to an ellipsis.
                if remaining - self.suffix.cell_len >= min(8, selector.cell_len):
                    remaining -= self.suffix.cell_len
                available = min(available, remaining)
            selector.truncate(max(1, available), overflow="ellipsis")
            row.append_text(selector)
        row.append_text(self.suffix)
        row.append("\n")
        append_context_reason(
            row, self.reason, indent=self.indent, line_cell_limit=reason_limit
        )
        return row


@dataclass(frozen=True)
class ResponsiveMemoryReadsSection:
    """Reflow targeted selectors at paint time without assigning hints twice."""

    rows: tuple[_MemoryRow, ...]
    overflow: Text

    @cached_property
    def logical_text(self) -> Text:
        return self.render()

    def render(self, width: int | None = None) -> Text:
        body = Text(end="")
        for row in self.rows:
            body.append_text(row.render(width))
        body.append_text(self.overflow)
        return body

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        yield from console.render(self.render(options.max_width), options)


def append_agent_memory_reads_section(
    text: Text,
    *,
    events: tuple[MemoryReadDisplayEvent, ...] = (),
    show_empty: bool = False,
    hint_state: HeaderHintState | None = None,
    chips: dict[str, MemoryVersionChip] | None = None,
    version_pins: dict[str, MemoryVersionPin] | None = None,
    launch_row: MemoryLaunchRow | None = None,
    launch_pin: MemoryVersionPin | None = None,
    section_out: list[ResponsiveMemoryReadsSection] | None = None,
) -> None:
    """Append a MEMORY sub-section listing the agent_session's audited reads.

    *chips* maps read-event ids to their resolved version chips and
    *version_pins* to single-target pager pins; both append at the row
    end without reflowing the lane. *launch_row* renders first as the
    as-launched instruction row.
    """
    if not events and launch_row is None:
        if show_empty:
            append_context_lane_header(
                text,
                "MEMORY",
                label_style=COLOR_MEMORY_SUBHEADER,
                details="none recorded",
                details_style=COLOR_EMPTY,
            )
        return

    distinct_paths = len({target for item in events for target in item.owned_targets})
    distinct_agents = len({item.agent_label for item in events if item.agent_label})
    details = (
        f"{count_phrase(len(events), 'read')} · {count_phrase(distinct_paths, 'file')}"
    )
    other_projects = {
        item.event.target_project
        for item in events
        if is_foreign_memory_read(item.event)
    }
    if other_projects:
        details += f" · {count_phrase(len(other_projects), 'other project')}"
    if distinct_agents > 1:
        details += f" · {count_phrase(distinct_agents, 'agent')}"
    if launch_row is not None:
        if getattr(launch_row, "kind", "snapshot") == "bundle":
            details += " · Instructions as launched"
        else:
            details += " · AGENTS.md as launched"
    append_context_lane_header(
        text,
        "MEMORY",
        label_style=COLOR_MEMORY_SUBHEADER,
        details=details,
    )

    if launch_row is not None:
        _append_launch_row(
            text,
            launch_row,
            hint_state=hint_state,
            launch_pin=launch_pin,
        )

    visible = events[:MAX_VISIBLE_READS]
    show_role_column = any(item.agent_label for item in visible)
    rows: list[_MemoryRow] = []
    for item in visible:
        event = item.event
        hint_label = None
        pin = (version_pins or {}).get(event.id)
        marker = register_memory_read_report_hint(
            item, hint_state=hint_state, version_pin=pin
        )
        if marker is not None:
            hint_label = Text(f"{marker} ", style="bold #FFFF00")
        prefix = Text()
        reason_indent = append_lane_row(
            prefix,
            timestamp=event.timestamp,
            glyph=MEMORY_GLYPH,
            glyph_style=COLOR_MEMORY_GLYPH,
            primary="",
            primary_style=COLOR_MEMORY_PRIMARY,
            role_label=item.agent_label,
            show_role_column=show_role_column,
            hint_label=hint_label,
        )
        suffix = Text()
        if event.frontmatter_stripped:
            suffix.append(f"  {FRONTMATTER_MARKER}", style=COLOR_FRONTMATTER)
        chip = (chips or {}).get(event.id)
        if chip is not None:
            suffix.append_text(chip.as_text())
        rows.append(
            _MemoryRow(
                prefix,
                _display_selector(event),
                suffix,
                event.reason,
                reason_indent,
                memory_project_chip(event.target_project, event.target_kind)
                if event.target_project
                else None,
            )
        )

    overflow_text = Text()
    overflow = len(events) - len(visible)
    if overflow > 0:
        earliest = events[-1].event
        overflow_text.append(
            f"  + {overflow} more · {format_local_hhmm(earliest.timestamp)} earliest\n",
            style=COLOR_TRUNCATION,
        )

    section = ResponsiveMemoryReadsSection(tuple(rows), overflow_text)
    if section_out is not None and any(row.project for row in rows):
        section_out.append(section)
    text.append_text(section.logical_text)


def _append_launch_row(
    text: Text,
    launch_row: MemoryLaunchRow,
    *,
    hint_state: HeaderHintState | None,
    launch_pin: MemoryVersionPin | None,
) -> None:
    """Append the as-launched instruction row with its version chip."""
    from ._agent_context_common import COLOR_TIMESTAMP

    hint_label = None
    if launch_pin is not None:
        marker = _register_memory_version_pin(
            launch_pin,
            hint_state=hint_state,
            fallback_path=launch_pin.snapshot_path or launch_pin.subject,
        )
        if marker is not None:
            hint_label = Text(f"{marker} ", style="bold #FFFF00")
    text.append("  launch    ", style=COLOR_TIMESTAMP)
    text.append(f"{LAUNCH_GLYPH} ", style=COLOR_MEMORY_GLYPH)
    if hint_label is not None:
        text.append_text(hint_label)
    text.append(
        truncate_display(launch_row.display, PATH_LIMIT),
        style=COLOR_MEMORY_PRIMARY,
    )
    if launch_row.chip is not None:
        text.append_text(launch_row.chip.as_text())
    text.append("\n")


def _display_selector(event: object) -> str:
    selectors = getattr(event, "selectors", ())
    resolved_path = getattr(event, "resolved_path", "")
    if not resolved_path and selectors:
        return ", ".join(selectors)
    canonical_path = getattr(event, "canonical_path", "")
    return str(canonical_path) if canonical_path else "(unknown)"
