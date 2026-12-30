"""Shared SASE CONTEXT lane rendering helpers."""

from __future__ import annotations

from datetime import datetime

from rich.cells import cell_len
from rich.text import Text

from sase.bead.touch_glyphs import (
    CLOSED_GLYPH as _SHARED_CLOSED_GLYPH,
    CREATED_GLYPH as _SHARED_CREATED_GLYPH,
    EDITED_GLYPH as _SHARED_EDITED_GLYPH,
    READ_GLYPH as _SHARED_READ_GLYPH,
    REMOVED_GLYPH as _SHARED_REMOVED_GLYPH,
    REOPENED_GLYPH as _SHARED_REOPENED_GLYPH,
    VIEWED_GLYPH as _SHARED_VIEWED_GLYPH,
)
from sase.core.time import get_timezone

from ._helpers import PROMPT_PANEL_LINE_CELL_LIMIT, wrap_text_by_cells

# Maximum rendered-cell budget for a wrapped reason or note line, including
# leading indentation and prefixes. Callers may pass a tighter card width so
# split Context cards keep the same three-line note body in fewer columns.
REASON_LINE_CELL_LIMIT = PROMPT_PANEL_LINE_CELL_LIMIT
_MIN_REASON_CONTENT_CELLS = 24

COLOR_MEMORY_SUBHEADER = "bold #5FD7FF"
COLOR_GLOSSARY_SUBHEADER = "bold #D7875F"
COLOR_BEAD_SUBHEADER = "bold #FFAF00"
COLOR_PLAN_SUBHEADER = "bold #AF87FF"
COLOR_SKILLS_SUBHEADER = "bold #5FD75F"
COLOR_WORKSPACE_SUBHEADER = "bold #FF87D7"
COLOR_ARTIFACTS_SUBHEADER = "bold #5F87FF"
COLOR_SUMMARY = "dim"
COLOR_TIMESTAMP = "dim"
COLOR_MEMORY_GLYPH = "bold #5FD7FF"
COLOR_MEMORY_PRIMARY = "#87D7FF"
COLOR_GLOSSARY_GLYPH = "bold #D7875F"
COLOR_GLOSSARY_PRIMARY = "#D7AF87"
COLOR_BEAD_PRIMARY = "bold #FFD75F"
COLOR_PLAN_PRIMARY = "bold #D7AFFF"
COLOR_SKILL_GLYPH = "bold #5FD75F"
COLOR_SKILL_NAME = "bold #87FF87"
COLOR_WORKSPACE_GLYPH = "bold #FF87D7"
COLOR_WORKSPACE_NAME = "bold #FFAFD7"
COLOR_WORKSPACE_PATH = "dim #D7AFD7"
COLOR_WORKSPACE_OBSERVED = "italic #D7D7AF"
COLOR_WORKSPACE_MEMORY_READ = "#5FD75F"
COLOR_WORKSPACE_MEMORY_UNREAD = "dim"
COLOR_WORKSPACE_MEMORY_UNREAD_CHANGED = "bold #FFAF00"
COLOR_ARTIFACTS_PRIMARY = "bold #87AFFF"
COLOR_ARTIFACT_READ_GLYPH = "bold #5F87FF"
COLOR_ARTIFACT_READ_PRIMARY = "#87AFFF"
COLOR_ARTIFACT_FILE_PATH = "#87AFFF"
COLOR_ARTIFACT_FILE_BASENAME = "bold #87AFFF"
COLOR_EXTERNAL_REPO_GLYPH = "bold #FFAF00"
COLOR_EXTERNAL_REPO_NAME = "bold #FFD787"
COLOR_FRONTMATTER = "dim italic"
COLOR_REASON = "#D7D7AF"
COLOR_TRUNCATION = "dim italic"
COLOR_EMPTY = "dim italic"

#: The key that shows what a folded preview leaves out.
FOLD_HINT = "zz to show"
COLOR_ROLE = "italic #AF87FF"
COLOR_BEAD_CLOSED_GLYPH = "bold #5FD75F"
COLOR_BEAD_CLOSED_CAP = "#5FD75F"
COLOR_BEAD_CLOSED_PILL = "bold #1A1A1A on #5FD75F"
COLOR_BEAD_CLOSED_MUTED_GLYPH = "bold #8A8A8A"
COLOR_BEAD_CLOSED_MUTED_CAP = "#8A8A8A"
COLOR_BEAD_CLOSED_MUTED_PILL = "bold #1A1A1A on #8A8A8A"
COLOR_BEAD_RESOLUTION = "italic #BCBCBC"
COLOR_BEAD_REOPENED_SINCE = "italic #D7AF5F"
COLOR_BEAD_CLOSED_STALE = "dim strike"
COLOR_BEAD_CREATED_CAP = "#FFAF00"
COLOR_BEAD_CREATED_PILL = "bold #1A1A1A on #FFAF00"
COLOR_BEAD_CREATED_CHIP = "#FFAF00"

MEMORY_GLYPH = _SHARED_VIEWED_GLYPH
ARTIFACT_READ_GLYPH = _SHARED_READ_GLYPH
BEAD_CREATED_GLYPH = _SHARED_CREATED_GLYPH
BEAD_CLOSED_GLYPH = _SHARED_CLOSED_GLYPH
BEAD_REOPENED_GLYPH = _SHARED_REOPENED_GLYPH
BEAD_EDITED_GLYPH = _SHARED_EDITED_GLYPH
BEAD_REMOVED_GLYPH = _SHARED_REMOVED_GLYPH
GLOSSARY_GLYPH = "◈"
SKILL_GLYPH = "◆"
WORKSPACE_GLYPH = "▣"
EXTERNAL_REPO_GLYPH = "◆"
REASON_GLYPH = "↳"
FRONTMATTER_MARKER = "↩ frontmatter"
WORKSPACE_PATH_CONNECTOR = "→"

_ROW_LEADING = "  "
_ROW_AFTER_TIMESTAMP = "  "
_ROW_GLYPH_SEPARATOR = " "
_ROW_TIMESTAMP_DISPLAY = "HH:MM:SS"
CONTEXT_REASON_INDENT = len(
    f"{_ROW_LEADING}{_ROW_TIMESTAMP_DISPLAY}{_ROW_AFTER_TIMESTAMP}"
    f"{MEMORY_GLYPH}{_ROW_GLYPH_SEPARATOR}"
)

# Compact responsibility column rendered between timestamp and glyph for
# attributed (agent-agent_session) rows. Labels are truncated to ROLE_LABEL_LIMIT so
# the ljust to ROLE_COLUMN_WIDTH always leaves at least one space before the
# glyph; non-attributed rows in an attributed lane render a blank column so
# the glyph/primary/reason columns stay aligned.
ROLE_LABEL_LIMIT = 6
ROLE_COLUMN_WIDTH = 7


def format_local_hhmmss(iso_timestamp: str) -> str:
    try:
        cleaned = iso_timestamp.replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        return dt.astimezone(get_timezone()).strftime("%H:%M:%S")
    except (ValueError, AttributeError):
        return "??:??:??"


def format_local_hhmm(iso_timestamp: str) -> str:
    try:
        cleaned = iso_timestamp.replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        return dt.astimezone(get_timezone()).strftime("%H:%M")
    except (ValueError, AttributeError):
        return "??:??"


def normalize_context_display(value: str) -> str:
    return " ".join(value.split())


def truncate_display(value: str, limit: int) -> str:
    value = normalize_context_display(value)
    if len(value) > limit:
        return value[: limit - 1] + "…"
    return value


def count_phrase(n: int, singular: str) -> str:
    suffix = "" if n == 1 else "s"
    return f"{n} {singular}{suffix}"


def more_lines_text(hidden: int) -> Text:
    """Return the tail that says how many folded lines a preview leaves out."""
    return Text(
        f"+{count_phrase(hidden, 'more line')} ({FOLD_HINT})",
        style=COLOR_TRUNCATION,
    )


def append_context_lane_header(
    text: Text,
    label: str,
    *,
    label_style: str,
    details: str | Text,
    details_style: str = COLOR_SUMMARY,
) -> None:
    text.append(f"▸ {label}", style=label_style)
    text.append(" · ", style=details_style)
    if isinstance(details, Text):
        text.append_text(details)
        text.append("\n")
    else:
        text.append(f"{details}\n", style=details_style)


def format_role_column(role_label: str | None) -> str:
    label = role_label or ""
    if len(label) > ROLE_LABEL_LIMIT:
        label = label[: ROLE_LABEL_LIMIT - 1] + "…"
    return f"{label:<{ROLE_COLUMN_WIDTH}}"


def append_lane_row(
    text: Text,
    *,
    timestamp: str,
    glyph: str,
    glyph_style: str,
    primary: str,
    primary_style: str,
    role_label: str | None = None,
    show_role_column: bool = False,
    hint_label: Text | None = None,
) -> int:
    # PLAN is a descriptive lane rather than an event log, so it deliberately
    # bypasses this shared timestamp/actor row shape. MEMORY, ARTIFACTS reads,
    # SKILLS, and WORKSPACES keep using it so their event columns remain aligned.
    text.append(
        f"{_ROW_LEADING}{format_local_hhmmss(timestamp)}{_ROW_AFTER_TIMESTAMP}",
        style=COLOR_TIMESTAMP,
    )
    extra_indent = 0
    if show_role_column:
        column = format_role_column(role_label)
        text.append(column, style=COLOR_ROLE)
        extra_indent = len(column)
    text.append(f"{glyph}{_ROW_GLYPH_SEPARATOR}", style=glyph_style)
    hint_indent = 0
    if hint_label is not None:
        text.append_text(hint_label)
        hint_indent = cell_len(hint_label.plain)
    text.append(primary, style=primary_style)
    return CONTEXT_REASON_INDENT + extra_indent + hint_indent


def append_context_reason(
    text: Text,
    reason: str,
    *,
    indent: int,
    line_cell_limit: int = REASON_LINE_CELL_LIMIT,
) -> None:
    reason = normalize_context_display(reason)
    # In a narrow Context card the lane-aligned indent would squeeze the reason
    # into a sliver that hard-breaks words, so give up indent before width.
    glyph_cells = cell_len(f"{REASON_GLYPH} ")
    indent = max(
        0,
        min(indent, line_cell_limit - glyph_cells - _MIN_REASON_CONTENT_CELLS),
    )
    prefix = f"{' ' * indent}{REASON_GLYPH} "
    prefix_cells = cell_len(prefix)
    continuation_prefix = " " * prefix_cells
    if not reason:
        text.append(f"{prefix}\n", style=COLOR_REASON)
        return

    available = max(1, line_cell_limit - prefix_cells)
    lines = wrap_text_by_cells(reason, available)
    text.append(prefix, style=COLOR_REASON)
    text.append(lines[0] + "\n", style=COLOR_REASON)
    for line in lines[1:]:
        text.append(continuation_prefix, style=COLOR_REASON)
        text.append(line + "\n", style=COLOR_REASON)
