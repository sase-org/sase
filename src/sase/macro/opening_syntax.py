"""Find launch syntax at the very start of prompt text."""

from __future__ import annotations

import re

from ._directive_types import (
    _DEPRECATED_DIRECTIVES,
    _DIRECTIVE_ALIASES,
    _DIRECTIVE_PATTERN,
    _KNOWN_DIRECTIVES,
)
from ._parsing_args import find_matching_paren_for_args


def opening_launch_token(text: str) -> str | None:
    """Return the launch syntax that opens *text*, or ``None``.

    That is a ``+<project>`` tag, a ``%{a | b}`` group, a known directive, or a
    reference to a known macro or workspace workflow. A tag needs no catalog, so
    a mistyped project counts too. Text such as ``# Heading``, ``#412``, ``+1``,
    or a token in backticks is not launch syntax.
    """
    body = text.lstrip()
    if body.startswith("+"):
        return _opening_tag(body)
    if body.startswith("%"):
        return _opening_directive(body)
    if body.startswith("#"):
        return _opening_macro(body)
    return None


def _opening_tag(body: str) -> str | None:
    from sase.project_tags import find_project_tags

    for tag in find_project_tags(body):
        if tag["start"] == 0:
            return body[: int(str(tag["end"]))]
    return None


def _opening_directive(body: str) -> str | None:
    from .alt_inspect import alternations

    for group in alternations(body):
        if group.start == 0:
            return body[: group.end]
    match = re.match(_DIRECTIVE_PATTERN, body)
    if match is None:
        return None
    name = _DIRECTIVE_ALIASES.get(match.group(1), match.group(1))
    if name not in _KNOWN_DIRECTIVES and name not in _DEPRECATED_DIRECTIVES:
        return None
    end = match.end()
    if match.group(2) is not None:
        paren_end = find_matching_paren_for_args(body, end - 1)
        end = end if paren_end is None else paren_end + 1
    return body[:end]


def _opening_macro(body: str) -> str | None:
    from ._parsing import iter_macro_references
    from .unresolved import find_unresolved_reference_names

    ref = next(iter(iter_macro_references(body)), None)
    if ref is None or ref.start != 0:
        return None
    end = ref.end
    if ref.shorthand_text_start is not None:
        # ``#name: text`` owns its whole paragraph; name only the reference.
        end = ref.shorthand_text_start
    token = body[:end].rstrip().rstrip(":")
    try:
        unknown = find_unresolved_reference_names(token)
    except Exception:  # noqa: BLE001 - an unreadable catalog knows no macros.
        return None
    return None if ref.name in unknown else token


__all__ = ["opening_launch_token"]
