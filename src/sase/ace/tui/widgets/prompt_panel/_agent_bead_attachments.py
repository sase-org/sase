"""The BEAD lane's attachment list and the ``v`` markers beside file names.

Everything here works from the bead's stored metadata: drawing the lane must
never look for the files themselves.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence

from rich.text import Text

from sase.bead.attachment_presentation import attachment_summary_parts
from sase.bead.model import BeadNoteAttachment

from ...bead_hint_targets import attachment_hint_target
from ._agent_context_common import (
    COLOR_REASON,
    COLOR_SUMMARY,
    COLOR_TRUNCATION,
    FOLD_HINT,
    count_phrase,
)
from ._agent_display_state import HeaderHintState

_HINT_MARKER_STYLE = "bold #FFFF00"


def attachment_list_text(
    attachments: Sequence[BeadNoteAttachment],
    *,
    hidden: int,
    hints: Mapping[str, int],
) -> Text:
    """Return one line per attachment, then how many more are folded away."""
    lines: list[Text] = []
    for attachment in attachments:
        line = Text()
        number = hints.get(attachment.name)
        if number is not None:
            line.append(f"[{number}] ", style=_HINT_MARKER_STYLE)
        name, details = attachment_summary_parts(attachment)
        line.append(name, style=COLOR_REASON)
        if details:
            line.append(f" · {details}", style=COLOR_SUMMARY)
        lines.append(line)
    if hidden:
        lines.append(
            Text(
                f"+{count_phrase(hidden, 'more attachment')} ({FOLD_HINT})",
                style=COLOR_TRUNCATION,
            )
        )
    return Text("\n").join(lines)


def attachment_names_in(text: str, names: Iterable[str]) -> tuple[str, ...]:
    """Return which *names* appear in *text*, in order of first mention."""
    pattern = _mention_pattern(names)
    if pattern is None:
        return ()
    return tuple(dict.fromkeys(match["name"] for match in pattern.finditer(text)))


def mark_attachment_names(text: Text, hints: Mapping[str, int]) -> Text:
    """Return *text* with ``[N] `` before each mention of a numbered file."""
    pattern = _mention_pattern(hints)
    if pattern is None:
        return text
    mentions = list(pattern.finditer(text.plain))
    if not mentions:
        return text
    marked = Text()
    before, *pieces = text.divide(match.start() for match in mentions)
    marked.append_text(before)
    for match, piece in zip(mentions, pieces, strict=True):
        marked.append(f"[{hints[match['name']]}] ", style=_HINT_MARKER_STYLE)
        marked.append_text(piece)
    return marked


def number_attachments(
    bead_id: str, names: Iterable[str], hint_state: HeaderHintState
) -> dict[str, int]:
    """Give each of *names* the next hint number and register what it opens."""
    numbers: dict[str, int] = {}
    for name in names:
        target = attachment_hint_target(bead_id, name)
        if target is None:
            continue
        numbers[name] = hint_state.hint_counter
        hint_state.hint_mappings[hint_state.hint_counter] = target
        hint_state.hint_counter += 1
    return numbers


def _mention_pattern(names: Iterable[str]) -> re.Pattern[str] | None:
    """Match whole file names, never part of a path or of a longer name.

    A dot after the name ends a sentence unless more of a name follows it.
    """
    longest_first = sorted(filter(None, names), key=len, reverse=True)
    if not longest_first:
        return None
    return re.compile(
        r"(?:@attachment:|(?<![\w./\\-]))"
        rf"(?P<name>{'|'.join(map(re.escape, longest_first))})"
        r"(?![\w/\\-]|\.+[\w-])"
    )


__all__ = [
    "attachment_list_text",
    "attachment_names_in",
    "mark_attachment_names",
    "number_attachments",
]
