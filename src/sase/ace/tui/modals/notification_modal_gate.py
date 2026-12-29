"""Always-populated gate and summary detail panes for the notification modal."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from rich.console import Group, RenderableType
from rich.rule import Rule
from rich.table import Table
from rich.text import Text

from sase.ace.tui.util.pump_tasks import spawn_pump_free_task
from sase.notification_gates.models import GateError, GateInputField, validate_color
from sase.notification_gates.paths import resolve_notification_bundle
from sase.notification_gates.presentation import gate_chip_from_action_data
from sase.notification_gates.registry import adapter_for_action
from sase.notification_gates.summary import (
    GateSummary,
    GateSummaryBranch,
    GateSummaryOption,
    gate_summary_from_notification,
    load_gate_summary,
)
from sase.notifications import Notification, format_relative_until
from sase.plan_tier_presentation import plan_tier_presentation

from .gate_input_panel_model import option_input_count_label
from .gate_notes import GateNotes, NoteBlock, NoteRange, NoteRole, parse_gate_notes
from .gate_primary_footer import primary_action_badge_for_label
from .notification_modal_constants import notification_action_badge
from .notification_modal_plus_ones import plus_one_evidence_renderables
from .notification_modal_palette import (
    PANE_ACCENT,
    PANE_ANSWERED,
    PANE_AWAITING,
    PANE_ERROR,
    PANE_KEY,
    PANE_MUTED,
    PANE_RULE,
    PANE_WARN,
)
from .notification_modal_tags import notification_display_tags, shorten_notification_tag

_TERMINAL_STATUSES = frozenset({"answered", "cancelled", "timed_out"})
_STATUS_ROW_RIGHT_MAX_CELLS = 40
_NOTE_STYLES: dict[NoteRole, str] = {
    "label": f"bold {PANE_ACCENT}",
    "marker": f"bold {PANE_ACCENT}",
    "strong": "bold",
    "delimiter": PANE_MUTED,
    "hash": PANE_MUTED,
    "code": PANE_KEY,
    "backtick": PANE_MUTED,
    "fence": PANE_MUTED,
}
_GateSummaryCacheEntry = tuple[tuple[int, ...], GateSummary]


class NotificationGateMixin:
    """Render a live decision card for every gate-backed notification."""

    def _render_gate_pane(
        self: Any, notification: Notification
    ) -> tuple[str, RenderableType] | None:
        """Return the gate pane title and content, or ``None`` for a non-gate row."""
        cache: dict[str, _GateSummaryCacheEntry] = getattr(
            self, "_gate_summary_cache", {}
        )
        cached = cache.get(notification.id)
        loading = cached is None
        summary = (
            cached[1]
            if cached is not None
            else gate_summary_from_notification(notification)
        )
        if summary is None:
            return None

        self._schedule_gate_summary_refresh(notification.id)

        renderables: list[RenderableType] = [_status_row(summary), _meta_row(summary)]
        chip_row = _chip_row(notification)
        if chip_row is not None:
            renderables.append(chip_row)
        if loading:
            renderables.append(Text("loading decision…", style=f"{PANE_MUTED} italic"))
        renderables.append(Text(""))
        renderables.extend(
            _context_group(
                notification, formatted=_opens_custom_gate_modal(notification)
            )
        )
        renderables.extend(_decision_group(summary))
        attachments = _attachments_group(self, summary)
        if attachments:
            renderables.append(Text(""))
            renderables.extend(attachments)
        errors = _errors_group(summary)
        if errors:
            renderables.append(Text(""))
            renderables.extend(errors)

        return summary.title, Group(*renderables)

    def _schedule_gate_summary_refresh(self: Any, notification_id: str) -> None:
        """Debounce bundle enrichment so a burst of highlight moves loads once."""
        debouncer = getattr(self, "_gate_summary_debouncer", None)
        if debouncer is None:
            return
        debouncer.schedule(lambda: self._spawn_gate_summary_task(notification_id))

    def _spawn_gate_summary_task(self: Any, notification_id: str) -> None:
        """Fire the off-pump enrichment task; the debounce callback stays thin."""
        spawn_pump_free_task(
            self,
            self._load_gate_summary(notification_id),
            name=f"gate-summary:{notification_id}",
            registry_attr="_gate_summary_tasks",
        )

    async def _load_gate_summary(self: Any, notification_id: str) -> None:
        """Enrich the cached gate summary for one notification off the UI thread."""
        notification = next(
            (n for n in self._notifications if n.id == notification_id), None
        )
        if notification is None:
            return
        cached = self._gate_summary_cache.get(notification_id)
        resolved = await asyncio.to_thread(_resolve_gate_summary, notification, cached)
        if resolved is None:
            return
        self._gate_summary_cache[notification_id] = resolved
        current = self._get_highlighted_notification()
        if current is not None and current.id == notification_id:
            self._display_file(current)


class NotificationSummaryMixin:
    """Render a compact summary card for every other notification row."""

    def _render_summary_pane(
        self: Any, notification: Notification
    ) -> tuple[str, RenderableType]:
        """Return the summary pane title and content; this never returns ``None``."""
        grid = Table.grid(expand=True, padding=(0, 1))
        grid.add_column(ratio=1)
        grid.add_column(justify="right")
        badge = notification_action_badge(
            notification.action,
            notification.action_data,
        )
        badge_style = (
            plan_tier_presentation("legend").rich_style
            if badge == "[legend]"
            else f"bold {PANE_ACCENT}"
        )
        grid.add_row(
            Text(notification.sender, style="bold"),
            Text(badge, style=badge_style) if badge else Text(""),
        )

        renderables: list[RenderableType] = [grid, Text("")]
        renderables.extend(_context_group(notification))
        renderables.append(Text(""))
        if notification.files:
            total = len(notification.files)
            current = getattr(self, "_current_file_index", 0)
            index = min(max(current, 0), total - 1) + 1
            name = os.path.basename(notification.files[index - 1])
            renderables.append(
                Text(f"{index}/{total} · {name}   C-n · C-p", style=PANE_MUTED)
            )
        else:
            renderables.append(Text("no attachments", style=PANE_MUTED))

        return "Notification", Group(*renderables)


def _status_row(summary: GateSummary) -> Table:
    left = Text()
    right = Text(justify="right")
    if summary.status == "pending":
        left.append("● Awaiting your decision", style=f"bold {PANE_AWAITING}")
        right.append("press Enter to review", style=f"bold {PANE_KEY}")
    elif summary.status == "answered":
        left.append("✓ Answered", style=f"bold {PANE_ANSWERED}")
        labels = ", ".join(
            option.label
            for branch in summary.branches
            for option in branch.options
            if option.selected
        )
        chosen_text = f"you chose {labels}" if labels else "response recorded"
        right = Text(chosen_text, justify="right", style=PANE_MUTED, no_wrap=True)
        right.truncate(_STATUS_ROW_RIGHT_MAX_CELLS, overflow="ellipsis")
    elif summary.status == "cancelled":
        left.append("⊘ Cancelled", style=f"bold {PANE_MUTED}")
        right.append("no longer actionable", style=PANE_MUTED)
    elif summary.status == "timed_out":
        left.append("⧗ Timed out", style=f"bold {PANE_WARN}")
        right.append("the deadline passed", style=PANE_MUTED)
    elif summary.status == "overdue":
        left.append("● Awaiting your decision", style=f"bold {PANE_WARN}")
        right.append("past its deadline", style=PANE_MUTED)
    else:
        left.append("▲ Gate details unavailable", style=f"bold {PANE_ERROR}")
        right.append("press d to debug", style=PANE_KEY)

    table = Table.grid(expand=True, padding=(0, 1))
    table.add_column(ratio=1)
    table.add_column(justify="right")
    table.add_row(left, right)
    return table


def _meta_row(summary: GateSummary) -> Table:
    left = Text(style=PANE_MUTED)
    if summary.unavailable_reason:
        left.append(summary.unavailable_reason)
    elif summary.status == "pending" and summary.deadline_at:
        left.append(f"expires in {format_relative_until(summary.deadline_at)}")
    right = Text(f"{summary.kind} gate · {summary.request_id}", style=PANE_MUTED)

    table = Table.grid(expand=True, padding=(0, 1))
    table.add_column(ratio=1)
    table.add_column(justify="right")
    table.add_row(left, right)
    return table


def _chip_style(color: str | None) -> str:
    """Foreground-only style; a malformed colour degrades to uncoloured bold."""
    try:
        validated = validate_color(color, "presentation.chip")
    except (AttributeError, GateError, TypeError):
        validated = None
    if validated is None:
        return "bold"
    return f"bold {validated}"


def _chip_row(notification: Notification) -> Table | None:
    """Return the identity chip row, or ``None`` when no chip was declared."""
    chip = gate_chip_from_action_data(notification.action_data)
    if chip is None:
        return None
    table = Table.grid(expand=True, padding=(0, 1))
    table.add_column(ratio=1)
    table.add_row(Text(f"{chip.glyph} {chip.label}", style=_chip_style(chip.color)))
    return table


def _opens_custom_gate_modal(notification: Notification) -> bool:
    """Return whether Enter reviews this row in the shared custom-gate modal.

    Sudo requests declare the generic form too, but they have their own modal.
    """
    adapter = adapter_for_action(notification.action)
    return adapter is not None and adapter.generic_form and adapter.kind != "sudo"


def _formatted_notes(notes: list[str]) -> list[RenderableType]:
    """Lay the notes out as the custom-gate modal does, minus the copy marks."""
    parsed = parse_gate_notes(notes)
    parts: list[RenderableType] = []
    for block in parsed.blocks:
        parts.extend(Text("") for _ in range(block.gap))
        parts.append(_note_block(parsed, block))
    return parts


def _note_block(notes: GateNotes, block: NoteBlock) -> RenderableType:
    if block.rows[0].head is None:
        return Group(*(_note_text(notes, row.body) for row in block.rows))
    table = Table.grid(expand=True, padding=(0, 1, 0, 0))
    table.add_column(no_wrap=True)
    table.add_column(ratio=1, overflow="fold")
    for row in block.rows:
        head = Text("") if row.head is None else _note_text(notes, row.head)
        table.add_row(head, _note_text(notes, row.body))
    return table


def _note_text(notes: GateNotes, cell: NoteRange) -> Text:
    text = Text(notes.source(cell))
    for start, end, role in notes.shown_spans(cell, text.plain):
        text.stylize(_NOTE_STYLES.get(role, ""), start, end)
    return text


def _context_group(
    notification: Notification, *, formatted: bool = False
) -> list[RenderableType]:
    parts: list[RenderableType] = []
    if formatted and any(note.strip() for note in notification.notes):
        parts.extend(_formatted_notes(notification.notes))
    elif notification.notes:
        parts.append(Text("\n".join(notification.notes)))
    else:
        parts.append(Text("No context was provided.", style=f"{PANE_MUTED} italic"))

    tags = notification_display_tags(notification)
    if tags:
        tag_line = Text()
        for index, tag in enumerate(tags):
            if index:
                tag_line.append("  ")
            tag_line.append(
                f"#{shorten_notification_tag(tag)}", style=f"{PANE_MUTED} {PANE_KEY}"
            )
        parts.append(tag_line)
    parts.extend(plus_one_evidence_renderables(notification))
    return parts


def _decision_group(summary: GateSummary) -> list[RenderableType]:
    if not summary.branches:
        return []
    parts: list[RenderableType] = [Rule(style=PANE_RULE)]

    header = Table.grid(expand=True, padding=(0, 1))
    header.add_column(ratio=1)
    header.add_column(justify="right")
    header.add_row(
        Text("Decision", style="bold"), Text(summary.query, style=PANE_MUTED)
    )
    parts.append(header)

    terminal = summary.status in _TERMINAL_STATUSES
    for index, branch in enumerate(summary.branches, start=1):
        parts.append(_branch_block(branch, index, terminal))

    decisions_block = _plan_decisions_block(summary)
    if decisions_block is not None:
        parts.append(decisions_block)

    if summary.feedback:
        parts.append(Text("Note", style="bold"))
        parts.append(Text(summary.feedback))
    return parts


def _branch_block(
    branch: GateSummaryBranch, index: int, terminal: bool
) -> RenderableType:
    chosen = any(option.selected for option in branch.options)
    header_left = Text()
    header_left.append("▸ " if branch.is_primary else "  ")
    header_left.append(f"{index} ")
    if branch.icon:
        header_left.append(f"{branch.icon} ")
    header_left.append(
        branch.label, style=PANE_MUTED if (terminal and not chosen) else "bold"
    )

    grid = Table.grid(expand=True, padding=(0, 1))
    grid.add_column(ratio=1)
    grid.add_column(justify="right")
    if branch.is_primary:
        grid.add_row(header_left, primary_action_badge_for_label(branch.label, "enter"))
    else:
        grid.add_row(header_left, Text(""))

    multi = len(branch.options) > 1
    for option in branch.options:
        grid.add_row(*_option_row(option, multi=multi, pending=not terminal))
        for line in _option_input_lines(option, terminal=terminal):
            grid.add_row(line, Text(""))
    return grid


def _option_row(
    option: GateSummaryOption, *, multi: bool, pending: bool = True
) -> tuple[Text, Text]:
    left = Text("     ")
    if option.selected:
        left.append("● ", style=f"bold {PANE_ANSWERED}")
    elif multi:
        left.append("☑ " if option.default_selected else "☐ ")
    left.append(option.label)
    if option.argv:
        left.append(f"  · {' '.join(option.argv)}", style=PANE_MUTED)

    right = Text()
    if pending:
        summary = _pending_option_summary(option)
        if summary:
            right.append(summary, style=f"{PANE_MUTED} italic")
    return left, right


def _pending_option_summary(option: GateSummaryOption) -> str:
    """Pending-state ``✎ n inputs`` / note wording for one option row."""
    parts: list[str] = []
    visible_fields = [
        field
        for field in option.input_fields
        if not str(getattr(field, "id", "")).startswith("decision_")
    ]
    count_label = option_input_count_label(len(visible_fields))
    if count_label:
        parts.append(count_label)
    if option.feedback == "required":
        parts.append("note required" if count_label else "✎ note required")
    elif option.feedback == "optional":
        parts.append("note optional" if count_label else "✎ note optional")
    return " · ".join(parts)


def _option_input_lines(option: GateSummaryOption, *, terminal: bool) -> list[Text]:
    """Declared fields before an answer; submitted values after one.

    ``feedback`` is skipped here even when it rides along as an ordinary
    declared field, because the pane already shows it in the "Note" section.
    ``decision_*`` fields never appear here; the Decisions block owns them.
    """
    if terminal:
        if not option.selected or not option.submitted_input:
            return []
        labels = {field.id: field.label for field in option.input_fields}
        return [
            _submitted_input_line(labels.get(field_id, field_id), value)
            for field_id, value in option.submitted_input.items()
            if field_id != "feedback" and not str(field_id).startswith("decision_")
        ]
    return [
        _declared_input_line(field)
        for field in option.input_fields
        if field.id != "feedback" and not str(field.id).startswith("decision_")
    ]


def _plan_decisions_block(summary: GateSummary) -> RenderableType | None:
    """Return the Decisions block for a plan gate, or ``None``."""
    definitions = list(getattr(summary, "plan_decision_definitions", ()) or ())
    if not definitions:
        return None
    from .plan_decision_cards import collapsed_card

    values = dict(getattr(summary, "plan_decision_values", {}) or {})
    terminal = summary.status in _TERMINAL_STATUSES
    grid = Table.grid(expand=True, padding=(0, 1))
    grid.add_column(ratio=1)
    grid.add_row(Text("Decisions", style="bold"))
    for definition in definitions:
        decision_id = str(definition.get("id", ""))
        if not decision_id:
            continue
        effective = definition.get("effective_default", definition.get("default"))
        value = values.get(decision_id, effective)
        row: dict[str, Any] = {
            "id": decision_id,
            "kind": "toggle" if definition.get("kind") == "toggle" else "choice",
            "ask": str(definition.get("ask", "")),
            "default": effective,
            "value": value,
            "changed": value != effective,
            "choices": list(definition.get("choices", ()) or ()),
        }
        why = definition.get("why")
        if isinstance(why, str):
            row["why"] = why
        memory_definition = definition.get("memory")
        if memory_definition is not None:
            memory = memory_definition if isinstance(memory_definition, dict) else {}
            row["memory"] = {
                "selectors": [str(item) for item in memory.get("selectors", ())],
                "resolved": list(definition.get("resolved", ()) or ()),
                "provenance": str(
                    definition.get("provenance", "not_asked") or "not_asked"
                ),
                "quote": definition.get("requested", definition.get("quote")),
            }
            row_memory = row["memory"]
            for key in ("selectors", "resolved", "provenance", "quote"):
                if key in memory:
                    row_memory[key] = memory[key]
        card = collapsed_card(
            row,
            definition,
            40,
            read_only=terminal,
            preview_lines=2,
        )
        grid.add_row(card.renderable)
    return grid


def _declared_input_line(field: GateInputField) -> Text:
    line = Text("       ", style=f"{PANE_MUTED} italic")
    line.append(field.label)
    line.append(f" ({field.type.value})", style=PANE_MUTED)
    if field.required:
        line.append(" · required", style=PANE_MUTED)
    return line


def _submitted_input_line(label: str, value: object) -> Text:
    line = Text("       ", style=PANE_MUTED)
    line.append(f"{label}: ")
    line.append(_render_submitted_value(value), style="bold")
    return line


def _render_submitted_value(value: object) -> str:
    if isinstance(value, Mapping) and value.get("$redacted") is True:
        return "••• (redacted)"
    if isinstance(value, list):
        return ", ".join(_render_submitted_value(item) for item in value)
    return str(value)


def _attachments_group(self: Any, summary: GateSummary) -> list[RenderableType]:
    if not summary.attachments:
        return []
    total = len(summary.attachments)
    current = getattr(self, "_current_file_index", 0)
    index = min(max(current, 0), total - 1) + 1
    name = summary.attachments[index - 1]

    line = Text()
    line.append(f"{index}/{total} · {name}", style=PANE_MUTED)
    line.append("   C-n · C-p", style=PANE_MUTED)
    return [Text("Attachments", style="bold"), line]


def _errors_group(summary: GateSummary) -> list[RenderableType]:
    if summary.error_count <= 0:
        return []
    return [
        Text(
            f"▲ {summary.error_count} command error(s) — press d to debug",
            style=f"bold {PANE_ERROR}",
        )
    ]


def _resolve_gate_summary(
    notification: Notification, cached: _GateSummaryCacheEntry | None
) -> _GateSummaryCacheEntry | None:
    """Off-pump worker: recompute the bundle fingerprint and reload if it changed.

    Runs in a worker thread via ``asyncio.to_thread`` — never on the UI thread.
    """
    bundle = resolve_notification_bundle(notification)
    if bundle is None:
        fingerprint: tuple[int, ...] = ()
    else:
        fingerprint = (
            _mtime_ns(bundle.request),
            _mtime_ns(bundle.response),
            _mtime_ns(bundle.cancellation),
        )
    if cached is not None and cached[0] == fingerprint:
        return None
    summary = load_gate_summary(notification)
    if summary is None:
        return None
    return fingerprint, summary


def _mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return -1


__all__ = ["NotificationGateMixin", "NotificationSummaryMixin"]
