"""Take the lines that cover a whole job out of a prompt text, and add them back.

A plain ``%queue`` belongs to one launch. A ``%queue(..., role=...)`` line and the
``%urgency`` level belong to all the work that the launch starts, so they reach
every member of a swarm. A role line also outlives a rewrite of the plain fields.
"""

from __future__ import annotations

from collections.abc import Iterable

from ._directive_collect import collect_queue_directive_occurrences
from ._directive_edit_core import (
    directive_spans,
    insert_directive,
    protect_ignored_regions,
    remove_spans,
)


def take_queue_role_lines(text: str) -> tuple[str, tuple[str, ...]]:
    """Return *text* without its role lines, and the lines as they were written.

    Fenced code, disabled regions and ``%{...}`` branches stay as they are.
    """
    if "%q" not in text or "role" not in text:
        return text, ()
    protected, restore = protect_ignored_regions(text)
    occurrences = [
        occurrence
        for occurrence in collect_queue_directive_occurrences(protected)
        if any(arg.get("name") == "role" for arg in occurrence["args"])
    ]
    if not occurrences:
        return text, ()
    spans = [(start, end) for start, end in (o["source_span"] for o in occurrences)]
    return (
        restore(remove_spans(protected, spans)),
        tuple(restore(occurrence["source"]) for occurrence in occurrences),
    )


def take_job_lines(text: str) -> tuple[str, tuple[str, ...]]:
    """Return *text* without its role lines and its level, and those lines.

    Like :func:`take_queue_role_lines`, this leaves ignored text as it is.
    """
    text, lines = take_queue_role_lines(text)
    if "%u" not in text:
        return text, lines
    protected, restore = protect_ignored_regions(text)
    spans = list(
        directive_spans(
            protected,
            {"urgency"},
            remove_deprecated=False,
            remove_clan_shorthand=False,
        )
    )
    if not spans:
        return text, lines
    levels = (restore(protected[start:end]) for start, end in spans)
    return restore(remove_spans(protected, spans)), (*levels, *lines)


def add_job_lines(text: str, lines: Iterable[str]) -> str:
    """Put *lines* at the top of *text*, below any frontmatter."""
    block = "\n".join(lines)
    return insert_directive(text, block) if block else text


__all__ = ["add_job_lines", "take_job_lines", "take_queue_role_lines"]
