"""Take ``%queue(..., role=...)`` lines out of a prompt text, and add them back.

A plain ``%queue`` belongs to one launch. A role line belongs to all the work that
the launch starts, so it outlives a rewrite of the plain fields and reaches every
member of a swarm.
"""

from __future__ import annotations

from collections.abc import Iterable

from ._directive_collect import collect_queue_directive_occurrences
from ._directive_edit_core import (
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


def add_queue_role_lines(text: str, lines: Iterable[str]) -> str:
    """Put *lines* at the top of *text*, below any frontmatter."""
    block = "\n".join(lines)
    return insert_directive(text, block) if block else text


__all__ = ["add_queue_role_lines", "take_queue_role_lines"]
