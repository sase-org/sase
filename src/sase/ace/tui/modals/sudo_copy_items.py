"""Pure presentation helpers for the sudo request copy panel.

The sudo checklist cuts a long command to fit its row, so the panel is where a
reviewer gets the whole of it. A copied row runs without the reviewed working
directory, environment, and user, so the panel says that before anything is
pasted into a terminal.
"""

from __future__ import annotations

from collections.abc import Sequence

from .copy_as_types import CopyAsContext, CopyAsRow, CopyAsSection
from .gate_copy_items import GATE_VALUE_KEY_POOL
from .question_copy_items import (
    allocate_copy_keys,
    copy_panel_footer,
    first_line_summary,
    unknown_copy_key_message,
)

_COMMANDS_SECTION_ID = "sudo-commands"
_COMMAND_ONLY_NOTE = "The command only, without its directory, environment or user"
_ROW_PREVIEW_MAX_CHARS = 60


def _row_preview(command: str) -> tuple[str, str | None]:
    """Return one row's ``(preview, badge)``, cutting only the end.

    Every sudo command starts with an absolute path, which the shared preview
    helper would shorten in the middle. ``/usr/bin/bash -c '… apt-get update'``
    would then read as if it were ``/usr/…/apt-get update``.
    """
    first, remaining = first_line_summary(command)
    if len(first) > _ROW_PREVIEW_MAX_CHARS:
        first = first[: _ROW_PREVIEW_MAX_CHARS - 1] + "…"
    return first, f"+{remaining} lines" if remaining else None


def build_sudo_copy_context(
    commands: Sequence[tuple[str, str]], copied_texts: frozenset[str]
) -> CopyAsContext:
    """Build the panel for ``(reviewed id, complete command)`` pairs."""
    keys = allocate_copy_keys(len(commands), GATE_VALUE_KEY_POOL)
    rows: list[CopyAsRow] = []
    for key, (command_id, command) in zip(keys, commands, strict=True):
        preview, badge = _row_preview(command)
        rows.append(
            CopyAsRow(
                key=key,
                key_display=key or " ",
                target=f"sudo-command:{command_id}",
                label=command_id,
                section=_COMMANDS_SECTION_ID,
                marker="✓" if command in copied_texts else None,
                badge=badge,
                value=command,
                preview=preview,
            )
        )

    copied = sum(1 for row in rows if row.marker is not None)
    section_title = "COMMANDS"
    if copied:
        section_title += f" · {copied} of {len(rows)} copied"
    return CopyAsContext(
        group="sudo",
        subtitle=_COMMAND_ONLY_NOTE,
        unknown_context="sudo",
        rows=tuple(rows),
        title="Copy from sudo request",
        sections=(
            CopyAsSection(id=_COMMANDS_SECTION_ID, title=section_title, dim=True),
        ),
        footer=copy_panel_footer(keys),
        unknown_key_message=unknown_copy_key_message(keys, ()),
        # Rows past the last key share an empty one, so only a keyed row can be
        # named here. With none left the palette starts on its first row.
        initial_row_key=next(
            (row.key for row in rows if row.key and row.marker is None), None
        ),
        key_width=3,
        label_width=max((len(row.label) for row in rows), default=0),
        preview_pane=True,
        show_marker_gutter=True,
    )


__all__ = ["build_sudo_copy_context"]
