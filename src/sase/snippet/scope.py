"""Scope inference and plain-word capability badges for Snipstop snippets."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Literal

from sase.macro._directive_types import (
    _DEPRECATED_DIRECTIVES,
    _DIRECTIVE_ALIASES,
    _DIRECTIVE_PATTERN,
    _KNOWN_DIRECTIVES,
)
from sase.macro._fenced_blocks import protect_fenced_blocks_only

if TYPE_CHECKING:
    from sase.snippet.models import SnippetEntry

_SASE_DIRECTIVE_NAMES = frozenset(_KNOWN_DIRECTIVES | _DEPRECATED_DIRECTIVES | {"alt"})
_DIRECTIVE_RE = re.compile(_DIRECTIVE_PATTERN)
_ALT_GROUP_RE = re.compile(r"(?:^|(?<=[\s(\[{\"':]))%[\{\(]")
# Match SASE macro invocations (`#foo`, `#{foo}`, `#foo(...)`, `#foo:...`),
# intentionally excluding Snipstop snippet calls (`#[trigger]`), markdown headings
# (`# Heading`), and numeric references (`#123`).
_SASE_MACRO_REF_RE = re.compile(
    r"(?:^|(?<=[\s(\[{\"':]))#(?:\{[A-Za-z_][A-Za-z0-9_/-]*\}|[A-Za-z_][A-Za-z0-9_/-]*(?:[:(\s.,;!?)\]}]|$))"
)
_JINJA_DELIMITERS = ("{{", "{%", "{#")


def _contains_sase_syntax(text: str) -> bool:
    if any(delim in text for delim in _JINJA_DELIMITERS):
        return True
    if _ALT_GROUP_RE.search(text):
        return True
    for match in _DIRECTIVE_RE.finditer(text):
        raw_name = match.group(1)
        canonical = _DIRECTIVE_ALIASES.get(raw_name, raw_name)
        if canonical in _SASE_DIRECTIVE_NAMES:
            return True
    return bool(_SASE_MACRO_REF_RE.search(text))


def infer_default_snippet_scope(
    template: str,
    composed_template: str | None = None,
) -> Literal["global", "sase"]:
    """Infer ``sase`` when *template* uses SASE-only syntax, otherwise ``global``."""
    text = composed_template if composed_template is not None else template
    # Fenced examples are literal. Variables may occur mid-word in paths.
    if "\n" in text:
        text = protect_fenced_blocks_only(text, [])
    if "\n" in text or "#{" in text or _contains_sase_syntax(text):
        return "sase"
    return "global"


def snippet_capability_badge(
    entry: SnippetEntry | None = None,
    *,
    is_macro_derived: bool = False,
    scope: str = "global",
    capture_eligible: bool = True,
    capture_field_count: int = 0,
    capture_omission_reason: str | None = None,
) -> str:
    """Return the plain-word capability label for a catalog or preview entry."""
    if entry is not None:
        from sase.snippet.models import is_macro_derived_kind

        is_macro_derived = is_macro_derived_kind(entry.origin.kind)
        scope = entry.scope
        capture_eligible = entry.capture_eligible
        capture_field_count = entry.capture_field_count
        capture_omission_reason = entry.capture_omission_reason

    if is_macro_derived:
        return "Macro · read only"
    if scope == "global" and capture_omission_reason == "multiline":
        return "Global · Capture skips multiple lines"
    if scope != "global" or not capture_eligible:
        return "SASE only"
    if capture_field_count == 1:
        return "Capture ✓ · 1 field"
    if capture_field_count > 1:
        return f"Capture ✓ · {capture_field_count} fields"
    return "Capture ✓"


__all__ = [
    "infer_default_snippet_scope",
    "snippet_capability_badge",
]
